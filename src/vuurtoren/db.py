"""Database plumbing: the Money type, the engine factory, schema creation."""

import glob
import logging
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, override

from sqlalchemy import Connection, Engine, Float, Integer, String, create_engine, event
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

if TYPE_CHECKING:
    from alembic.config import Config


class Base(DeclarativeBase):
    """Declarative base for every table in tables.py."""

    # SQLAlchemy 2.1 maps a bare `float` to Double, 2.0 to Float. Both are REAL in
    # SQLite, so pinning Float keeps the migrated schema and the models in step on
    # either version without a table rebuild.
    type_annotation_map = {float: Float}  # noqa: RUF012  # read by SQLAlchemy, never mutated


_CENTS = Decimal("0.01")

# NOTE: SQLite has no exact decimal type, hence Money and ExactDecimal. Postgres would
# give exact decimals natively, at the cost of the single-file, self-hosted setup.


class Money(TypeDecorator[Decimal]):
    """Decimal in Python, integer eurocents in SQLite.

    SQLite has no decimal type and SQLAlchemy's Numeric silently round-trips through
    float there, so money is stored as an exact integer of minor units instead.
    """

    impl = Integer
    cache_ok = True

    @override
    def process_bind_param(self, value: Decimal | None, dialect: object) -> int | None:
        """Round a Decimal to whole eurocents for storage."""
        if value is None:
            return None
        return int((Decimal(value) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    @override
    def process_result_value(self, value: int | None, dialect: object) -> Decimal | None:
        """Turn stored eurocents back into a 2dp Decimal."""
        if value is None:
            return None
        return (Decimal(value) / 100).quantize(_CENTS)


class ExactDecimal(TypeDecorator[Decimal]):
    """Decimal in Python, exact-precision text in SQLite.

    For values that are not money — exchange rates, unit counts — where SQLAlchemy's
    Numeric would round-trip through a C double (lossy) and Money would quantize to
    cents (also lossy, just differently). This type stores the arbitrary-precision
    decimal verbatim as text, so it never loses digits either way.
    """

    impl = String
    cache_ok = True

    @override
    def process_bind_param(self, value: Decimal | None, dialect: object) -> str | None:
        """Serialise a Decimal to its exact text form."""
        if value is None:
            return None
        return str(value)

    @override
    def process_result_value(self, value: str | None, dialect: object) -> Decimal | None:
        """Parse the stored text back into a Decimal, digit for digit."""
        if value is None:
            return None
        return Decimal(value)


_MIGRATIONS = Path(__file__).parent / "migrations"
_BACKUPS_KEPT = 3
_log = logging.getLogger(__name__)


def default_db_path() -> Path:
    """The SQLite file the app opens, and the one the alembic CLI migrates.

    Both sides resolve it here so `alembic upgrade head` in a shell and the upgrade the
    app runs at startup can never end up pointed at different files.
    """
    env = os.environ.get("VUURTOREN_DB")
    return Path(env) if env else Path("data/vuurtoren.db")


def make_engine(path: Path | str) -> Engine:
    """Build the SQLite engine for `path`, with WAL, foreign keys and a busy timeout."""
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        # Python's sqlite3 driver picks where transactions begin, and it picks wrong: it
        # opens one before INSERT/UPDATE/DELETE but never before DDL, so DDL commits as
        # it runs and a migration that fails halfway leaves the half it managed. SQLite
        # has transactional DDL; only the driver throws it away. Handing BEGIN to
        # SQLAlchemy below gets it back.
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL admits one writer at a time and SQLite's default busy timeout is 0, so a
        # second writer fails instantly rather than waiting for the first to finish.
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    @event.listens_for(engine, "begin")
    def _begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN")

    return engine


def create_all(engine: Engine) -> None:
    """Create any table in tables.py that does not exist yet.

    This is the tests' fast path to a schema, and it only ever *adds* tables — it will
    not notice a column that appeared on a mapping after the file was written. Anything
    holding a database across a schema change wants `upgrade_to_head` instead;
    `test_migrations.py` pins the two to the same result.
    """
    from vuurtoren import tables  # noqa: F401, PLC0415 -- registers the mappings; top-level cycles

    Base.metadata.create_all(engine)


def alembic_config() -> Config:
    """An Alembic config pointed at the packaged migrations, with no ini file."""
    from alembic.config import Config  # noqa: PLC0415 -- alembic is not shipped to wasm

    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS))
    return config


def _head() -> str | None:
    from alembic.script import ScriptDirectory  # noqa: PLC0415 -- alembic is not shipped to wasm

    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def _revision(path: Path) -> str | None:
    """The revision the SQLite file at `path` is stamped with, read without writing to it.

    None for a file Alembic never touched. Raises `sqlite3.Error` for a locked or
    unreadable file, which must not pass for "never migrated".
    """
    # closing(): a sqlite3 connection's own context manager commits but never closes.
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        try:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
        except sqlite3.OperationalError as e:
            if "no such table" not in str(e):
                raise
            return None
    return row[0] if row else None


def at_head(path: Path) -> bool:
    """Whether the SQLite file at `path` has every migration applied.

    Reads the file only, so a reader that must not upgrade (the MCP server) can ask.
    Raises `sqlite3.Error` for a locked or unreadable file.
    """
    return _revision(path) == _head()


def _backup_before_upgrade(path: Path) -> None:
    """Copy a database that is about to be migrated to `<name>.pre-<rev>.bak` beside it.

    Several migrations drop columns or rewrite stored overrides, and the file is often
    the only copy of someone's plan. A file with tables but no revision (from before
    Alembic) is copied as `pre-unversioned`. Only the newest few backups are kept.

    Raises `RuntimeError` naming the file and its folder when the copy fails (a full
    disk, a read-only folder), so the upgrade never runs without one.
    """
    if not path.is_file():
        return
    tmp: Path | None = None
    try:
        if _revision(path) == _head():
            return
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".tmp")
        os.close(fd)
        tmp = Path(name)
        # backup() copies a consistent snapshot, WAL contents included; a file copy would not.
        with (
            closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(tmp)) as dst,
        ):
            src.backup(dst)
            # Read the revision from the copy, not the file: another process may have
            # migrated the file since the check above.
            tables = {r[0] for r in dst.execute("SELECT name FROM sqlite_master")}
            rev = (
                dst.execute("SELECT version_num FROM alembic_version").fetchone()[0]
                if "alembic_version" in tables
                else None
            )
        if not tables or rev == _head():
            tmp.unlink()
            return
        target = path.with_name(f"{path.name}.pre-{rev or 'unversioned'}.bak")
        tmp.replace(target)
    except (OSError, sqlite3.Error) as e:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        msg = f"could not back up {path} into {path.parent} before migrating it: {e}"
        raise RuntimeError(msg) from e
    _log.warning("backed up %s to %s before migrating it", path, target)
    others = sorted(
        (p for p in path.parent.glob(f"{glob.escape(path.name)}.pre-*.bak") if p != target),
        key=lambda p: p.stat().st_mtime_ns,
    )
    for old in others[: max(len(others) - (_BACKUPS_KEPT - 1), 0)]:
        old.unlink()


# Alembic's EnvironmentContext installs and removes its proxies in process-global module
# dicts, so two upgrades running at once corrupt each other's state — the symptom is a
# KeyError on teardown, not a database error. The app hits this on a cold start, where
# several requests land in the threadpool before the cached engine exists.
_UPGRADE_LOCK = threading.Lock()


def upgrade_to_head(engine: Engine) -> None:
    """Run every migration `engine`'s database has not seen yet.

    On an empty file that means creating the schema from scratch, so this is the only
    call the app needs at startup. A file that is behind gets a backup beside it first
    (see `_backup_before_upgrade`); when that copy fails, nothing is migrated.

    A no-op in the browser: alembic is not shipped to wasm (no wheel, and there are no
    migrations to replay against a database created fresh in MEMFS every load). The
    condition lives here rather than as a patch in the boot script, where nothing
    type-checks it.
    """
    if sys.platform == "emscripten":
        return

    from alembic import command  # noqa: PLC0415 -- alembic loads env.py, which imports this module

    config = alembic_config()
    with _UPGRADE_LOCK:
        if engine.url.database not in {None, "", ":memory:"}:
            _backup_before_upgrade(Path(engine.url.database))
        with engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
