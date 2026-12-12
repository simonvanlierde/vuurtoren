"""Read an Actual Budget export: account balances and average monthly spending and income.

The export is a zip of `db.sqlite` and `metadata.json`, at the root or inside one
folder. The file comes from the user, so it is a trust boundary:

- the size and member limits hold before a byte is decompressed, and the uncompressed
  limit is counted while reading, not taken from the zip's headers;
- the database is opened in memory, `query_only` and defensive, with an untrusted
  schema; every table read must be an ordinary table, an authorizer refuses any read
  through a view or trigger and anything but a read, and a deadline stops a slow query;
- every value is cast to the type Actual writes, so an odd row is refused or zeroed,
  never a crash.

Actual stores money as integer cents and dates as `YYYYMMDD` integers. A transfer is
one row per side, linked by `transferred_id`; a split is a parent row whose children
carry the amounts; a deleted row stays in the file with `tombstone = 1`.
"""

import json
import sqlite3
import time
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import PurePosixPath

MAX_COMPRESSED = 20 * 1024 * 1024
MAX_UNCOMPRESSED = 100 * 1024 * 1024
QUERY_SECONDS = 5
_NAMES = frozenset({"db.sqlite", "metadata.json"})
_TABLES = ("accounts", "transactions", "category_mapping", "categories", "category_groups")
_SQLITE_HEADER = b"SQLite format 3\x00"
_CENT = Decimal("0.01")
_ALLOWED = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION})

# The same rows as Actual's own `v_transactions_internal_alive` view: live rows, live
# split parents, categories resolved through `category_mapping`. Split parents are
# dropped because their children carry the amounts.
_ALIVE = """
    SELECT CAST(t.acct AS TEXT) AS account, CAST(IFNULL(t.amount, 0) AS INTEGER) AS amount,
           t.date, t.transferred_id, t.starting_balance_flag, cm.transferId AS category
    FROM transactions t
    LEFT JOIN category_mapping cm ON cm.id = t.category
    LEFT JOIN transactions parent ON t.isChild = 1 AND parent.id = t.parent_id
    WHERE typeof(t.date) = 'integer' AND t.acct IS NOT NULL AND IFNULL(t.isParent, 0) = 0
      AND IFNULL(t.tombstone, 0) = 0
      AND (IFNULL(t.isChild, 0) = 0 OR IFNULL(parent.tombstone, 1) = 0)
"""


class ActualImportError(ValueError):
    """The file is not a readable Actual Budget export; the message says why."""


@dataclass(frozen=True)
class ActualAccount:
    """One account and its balance, over every live transaction including future ones."""

    id: str
    name: str
    balance: Decimal
    offbudget: bool
    closed: bool


@dataclass(frozen=True)
class GroupSpending:
    """A category group's average monthly spending, net of refunds."""

    group: str | None
    """None for outflows with no category."""
    monthly_average: Decimal


@dataclass(frozen=True)
class ActualPreview:
    """What an export would bring in. Amounts are in the budget's own currency."""

    budget_name: str | None
    first_month: date | None
    """First day of the first month averaged; None when no complete month has data."""
    last_month: date | None
    """First day of the last month averaged."""
    months: int
    """Complete calendar months averaged over: up to 12, fewer for a younger budget."""
    accounts: list[ActualAccount]
    spending: list[GroupSpending]
    income_monthly_average: Decimal
    uncategorized_inflow_monthly_average: Decimal
    """Inflows with no category: neither income nor a refund, so the user decides."""
    currency: str | None = None
    """The budget's currency code when it is set and not EUR: amounts are not converted."""


def _members(data: bytes) -> dict[str, bytearray]:
    """The two files by bare name, after every limit has held."""
    if len(data) > MAX_COMPRESSED:
        msg = "The file is larger than 20 MB."
        raise ActualImportError(msg)
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        msg = "The file is not a zip archive, or its directory is damaged."
        raise ActualImportError(msg) from e
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        folders = {PurePosixPath(i.filename) for i in zf.infolist() if i.is_dir()}
        if len(infos) > len(_NAMES) or len(folders) > 1:
            msg = "The zip holds more members than an Actual export (db.sqlite, metadata.json)."
            raise ActualImportError(msg)
        paths = [PurePosixPath(i.filename) for i in infos]
        if any("\\" in i.filename for i in zf.infolist()) or any(
            p.is_absolute() or ".." in p.parts or len(p.parts) > 2 for p in [*paths, *folders]
        ):
            msg = "A zip member has a path outside the export folder."
            raise ActualImportError(msg)
        if {p.name for p in paths} != _NAMES or len({p.parent for p in paths} | folders) > 1:
            msg = "The zip must hold db.sqlite and metadata.json, as Actual exports them."
            raise ActualImportError(msg)
        out: dict[str, bytearray] = {}
        budget = MAX_UNCOMPRESSED
        for info in infos:
            buf = bytearray()
            try:
                with zf.open(info) as f:
                    while chunk := f.read(1 << 20):
                        buf += chunk
                        if len(buf) > budget:
                            msg = "The zip unpacks to more than 100 MB uncompressed."
                            raise ActualImportError(msg)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as e:
                msg = f"The zip member {info.filename} cannot be read: {e}"
                raise ActualImportError(msg) from e
            budget -= len(buf)
            out[PurePosixPath(info.filename).name] = buf
    return out


def _budget_name(raw: bytearray) -> str | None:
    try:
        meta = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        msg = "metadata.json is not valid JSON."
        raise ActualImportError(msg) from e
    name = meta.get("budgetName") if isinstance(meta, dict) else None
    return name if isinstance(name, str) else None


def _open(raw: bytearray, deadline: float) -> sqlite3.Connection:
    """The database in memory, locked down to reading ordinary tables until `deadline`."""
    if not raw.startswith(_SQLITE_HEADER):
        msg = "db.sqlite is not an SQLite database."
        raise ActualImportError(msg)
    db = sqlite3.connect(":memory:")
    db.text_factory = lambda b: b.decode(errors="replace")
    db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)  # noqa: FBT003 -- positional-only
    db.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)  # noqa: FBT003 -- positional-only
    # A generated column can build a string of gigabytes in one step, which the deadline
    # cannot interrupt. Actual's own values are names and ids, far under 1 MiB.
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1 << 20)
    db.deserialize(raw)
    db.execute("PRAGMA query_only = ON")
    db.execute("PRAGMA cell_size_check = ON")
    for name in _TABLES:
        row = db.execute("SELECT type, sql FROM sqlite_schema WHERE name = ?", (name,)).fetchone()
        if row is None or row[0] != "table" or str(row[1]).upper().startswith("CREATE VIRTUAL"):
            msg = f"db.sqlite has no {name} table, so it is not an Actual Budget database."
            raise ActualImportError(msg)

    def authorize(
        action: int, _a: str | None, _b: str | None, _db: str | None, via: str | None
    ) -> int:
        # `via` names the view or trigger an access comes through: the file's own SQL.
        ok = action in _ALLOWED and via is None
        return sqlite3.SQLITE_OK if ok else sqlite3.SQLITE_DENY

    db.set_authorizer(authorize)
    db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
    return db


def read_actual_export(data: bytes, today: date | None = None) -> ActualPreview:
    """Read an export zip's accounts, average monthly spending per category group, and income.

    Balances are the sum of every live transaction. Spending and income count only
    on-budget accounts, and leave out starting balances and every transfer. A transfer
    to an off-budget account can carry a category in Actual, and Actual's spending report
    counts it; here it is saving, not spending, so these totals can be lower than
    Actual's. Spending is outflow net of refunds, positive.

    The averages cover up to 12 complete calendar months: rows dated after `today`
    (default: the real today) are ignored, and a first or last month the data only
    partly covers is dropped. Each average is the window's total over its months,
    rounded to the cent.
    """
    try:
        return _read_export(data, today)
    except ActualImportError:
        raise
    except (ValueError, RecursionError) as e:
        # A date at the calendar's edge, or JSON nested past the recursion limit.
        msg = f"The file holds a value Actual does not write ({e})."
        raise ActualImportError(msg) from e


def _read_export(data: bytes, today: date | None) -> ActualPreview:
    members = _members(data)
    budget_name = _budget_name(members["metadata.json"])
    deadline = time.monotonic() + QUERY_SECONDS
    try:
        db = _open(members.pop("db.sqlite"), deadline)
    except (sqlite3.Error, MemoryError) as e:
        msg = f"db.sqlite cannot be opened ({e})."
        raise ActualImportError(msg) from e
    try:
        return _read(db, budget_name, today or date.today())  # noqa: DTZ011 -- a calendar day
    except sqlite3.Error as e:
        if time.monotonic() > deadline:
            msg = f"Reading db.sqlite took longer than {QUERY_SECONDS} s."
        else:
            msg = f"db.sqlite is not an Actual Budget database ({e})."
        raise ActualImportError(msg) from e
    except (TypeError, ArithmeticError) as e:
        msg = f"db.sqlite holds a value Actual does not write ({e})."
        raise ActualImportError(msg) from e
    finally:
        db.close()


def _from_cents(cents: int, months: int = 1) -> Decimal:
    return (Decimal(cents) / 100 / months).quantize(_CENT)


def _day(yyyymmdd: int) -> date:
    try:
        return date(yyyymmdd // 10000, yyyymmdd // 100 % 100, yyyymmdd % 100)
    except ValueError as e:
        msg = f"A transaction has an invalid date ({yyyymmdd})."
        raise ActualImportError(msg) from e


def _month_start(d: date, shift: int = 0) -> date:
    index = d.year * 12 + d.month - 1 + shift
    return date(index // 12, index % 12 + 1, 1)


def _foreign_currency(db: sqlite3.Connection) -> str | None:
    exists = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name = 'preferences' AND type = 'table'"
    ).fetchone()
    if not exists:
        return None
    row = db.execute(
        "SELECT CAST(value AS TEXT) FROM preferences WHERE id = 'defaultCurrencyCode'"
    ).fetchone()
    code = (row[0] or "").strip().upper() if row else ""
    return code if code and code != "EUR" else None


def _read(db: sqlite3.Connection, budget_name: str | None, today: date) -> ActualPreview:
    accounts = [
        ActualAccount(
            id=id_,
            name=name,
            balance=_from_cents(balance),
            offbudget=bool(off),
            closed=bool(closed),
        )
        for id_, name, balance, off, closed in db.execute(
            f"""SELECT CAST(a.id AS TEXT), IFNULL(CAST(a.name AS TEXT), ''),
                       IFNULL(SUM(t.amount), 0), IFNULL(a.offbudget, 0), IFNULL(a.closed, 0)
                FROM accounts a LEFT JOIN ({_ALIVE}) t ON t.account = CAST(a.id AS TEXT)
                WHERE IFNULL(a.tombstone, 0) = 0
                GROUP BY a.id ORDER BY a.sort_order, a.name"""  # noqa: S608 -- _ALIVE is a constant
        )
    ]
    rows = [
        (_day(d), amount, group, is_income, categorized)
        for d, amount, group, is_income, categorized in db.execute(
            f"""SELECT t.date, t.amount, CAST(g.name AS TEXT), IFNULL(c.is_income, 0),
                       c.id IS NOT NULL
                FROM ({_ALIVE}) t
                JOIN accounts a ON CAST(a.id AS TEXT) = t.account
                 AND IFNULL(a.tombstone, 0) = 0 AND IFNULL(a.offbudget, 0) = 0
                LEFT JOIN categories c ON c.id = t.category AND IFNULL(c.tombstone, 0) = 0
                LEFT JOIN category_groups g ON g.id = c.cat_group AND IFNULL(g.tombstone, 0) = 0
                WHERE t.transferred_id IS NULL AND IFNULL(t.starting_balance_flag, 0) = 0"""  # noqa: S608 -- _ALIVE is a constant
        )
    ]
    currency = _foreign_currency(db)
    months = 0
    if rows:
        first = min(r[0] for r in rows)
        # A month is complete once it has ended; the data's first month counts only
        # if it has a row on the 1st.
        last_month = min(_month_start(max(r[0] for r in rows)), _month_start(today, -1))
        first_month = max(
            _month_start(first, 0 if first.day == 1 else 1), _month_start(last_month, -11)
        )
        months = (
            (last_month.year - first_month.year) * 12 + last_month.month - first_month.month + 1
        )
    if months < 1:
        return ActualPreview(
            budget_name, None, None, 0, accounts, [], Decimal(0), Decimal(0), currency
        )
    end = _month_start(last_month, 1)
    spent: dict[str | None, int] = {}
    earned = inflow = 0
    for day, amount, group, is_income, categorized in rows:
        if not first_month <= day < end:
            continue
        if is_income:
            earned += amount
        elif not categorized and amount > 0:
            inflow += amount
        else:
            spent[group] = spent.get(group, 0) - amount
    return ActualPreview(
        budget_name=budget_name,
        first_month=first_month,
        last_month=last_month,
        months=months,
        accounts=accounts,
        spending=[GroupSpending(g, _from_cents(total, months)) for g, total in spent.items()],
        income_monthly_average=_from_cents(earned, months),
        uncategorized_inflow_monthly_average=_from_cents(inflow, months),
        currency=currency,
    )
