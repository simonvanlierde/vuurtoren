"""Read an Actual Budget export: account balances and 12-month spending and income.

The export is a zip of `db.sqlite` and `metadata.json`, at the root or inside one
folder. The file comes from the user, so it is a trust boundary: the size and member
limits below hold before any byte is decompressed, the database is opened in memory
with `query_only` set, and only base tables are read (never the file's own views).

Actual stores money as integer cents and dates as `YYYYMMDD` integers. A transfer is
one row per side, linked by `transferred_id`; a split is a parent row whose children
carry the amounts; a deleted row stays in the file with `tombstone = 1`.
"""

import json
import sqlite3
import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import PurePosixPath

MAX_COMPRESSED = 20 * 1024 * 1024
MAX_UNCOMPRESSED = 200 * 1024 * 1024
_NAMES = frozenset({"db.sqlite", "metadata.json"})
_CENT = Decimal("0.01")

# The same rows as Actual's own `v_transactions_internal_alive` view: live rows, live
# split parents, categories resolved through `category_mapping`. Split parents are
# dropped because their children carry the amounts.
_ALIVE = """
    SELECT t.acct AS account, t.amount, t.date, t.transferred_id, t.starting_balance_flag,
           cm.transferId AS category
    FROM transactions t
    LEFT JOIN category_mapping cm ON cm.id = t.category
    LEFT JOIN transactions parent ON t.isChild = 1 AND parent.id = t.parent_id
    WHERE t.date IS NOT NULL AND t.acct IS NOT NULL AND IFNULL(t.isParent, 0) = 0
      AND IFNULL(t.tombstone, 0) = 0
      AND (IFNULL(t.isChild, 0) = 0 OR IFNULL(parent.tombstone, 1) = 0)
"""


class ActualImportError(ValueError):
    """The file is not a readable Actual Budget export; the message says why."""


@dataclass(frozen=True)
class ActualAccount:
    """One account and its balance in euros."""

    id: str
    name: str
    balance: Decimal
    offbudget: bool
    closed: bool


@dataclass(frozen=True)
class GroupSpending:
    """A category group's average monthly spending in euros."""

    group: str | None
    """None for spending with no category."""
    monthly_average: Decimal


@dataclass(frozen=True)
class ActualPreview:
    """What an export would bring in."""

    budget_name: str | None
    as_of: date | None
    """Date of the latest transaction; the averaging window ends in its month."""
    months: int
    """Calendar months averaged over: up to 12, fewer for a younger budget."""
    accounts: list[ActualAccount]
    spending: list[GroupSpending]
    income_monthly_average: Decimal


def _members(data: bytes) -> dict[str, bytes]:
    """The two files by bare name, after every limit has held."""
    if len(data) > MAX_COMPRESSED:
        msg = "The file is larger than 20 MB."
        raise ActualImportError(msg)
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile as e:
        msg = "The file is not a zip archive."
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
        out: dict[str, bytes] = {}
        budget = MAX_UNCOMPRESSED
        for info in infos:
            # Read in chunks against the limit: the header's file_size is the sender's claim.
            buf = bytearray()
            try:
                with zf.open(info) as f:
                    while chunk := f.read(1 << 20):
                        buf += chunk
                        if len(buf) > budget:
                            msg = "The zip unpacks to more than 200 MB uncompressed."
                            raise ActualImportError(msg)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as e:
                msg = f"The zip member {info.filename} cannot be read: {e}"
                raise ActualImportError(msg) from e
            budget -= len(buf)
            out[PurePosixPath(info.filename).name] = bytes(buf)
    return out


def _budget_name(raw: bytes) -> str | None:
    try:
        meta = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        msg = "metadata.json is not valid JSON."
        raise ActualImportError(msg) from e
    name = meta.get("budgetName") if isinstance(meta, dict) else None
    return name if isinstance(name, str) else None


def _from_cents(cents: int) -> Decimal:
    return (Decimal(cents) / 100).quantize(_CENT)


def _average(cents: int, months: int) -> Decimal:
    return (Decimal(cents) / 100 / months).quantize(_CENT)


def _month_index(yyyymmdd: int) -> int:
    return (yyyymmdd // 10000) * 12 + (yyyymmdd // 100) % 100 - 1


def read_actual_export(data: bytes) -> ActualPreview:
    """Read an export zip's accounts, 12-month spending per category group, and income.

    Balances are the sum of every live transaction. Spending and income count only
    on-budget accounts, and leave out transfers (moving money is not spending it) and
    starting balances. Spending is outflow net of refunds, positive; each average is
    the window's total over its months, rounded to the cent.
    """
    members = _members(data)
    budget_name = _budget_name(members["metadata.json"])
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(members["db.sqlite"])
        db.execute("PRAGMA query_only = ON")
        return _read(db, budget_name)
    except sqlite3.Error as e:
        msg = f"db.sqlite is not an Actual Budget database ({e})."
        raise ActualImportError(msg) from e
    finally:
        db.close()


def _read(db: sqlite3.Connection, budget_name: str | None) -> ActualPreview:
    accounts = [
        ActualAccount(
            id=id_,
            name=name,
            balance=_from_cents(balance),
            offbudget=bool(off),
            closed=bool(closed),
        )
        for id_, name, balance, off, closed in db.execute(
            f"""SELECT a.id, a.name, IFNULL(SUM(t.amount), 0),
                       IFNULL(a.offbudget, 0), IFNULL(a.closed, 0)
                FROM accounts a LEFT JOIN ({_ALIVE}) t ON t.account = a.id
                WHERE IFNULL(a.tombstone, 0) = 0
                GROUP BY a.id ORDER BY a.sort_order, a.name"""  # noqa: S608 -- _ALIVE is a constant
        )
    ]
    rows = db.execute(
        f"""SELECT t.date, t.amount, g.name, IFNULL(c.is_income, 0)
            FROM ({_ALIVE}) t
            JOIN accounts a ON a.id = t.account
             AND IFNULL(a.tombstone, 0) = 0 AND IFNULL(a.offbudget, 0) = 0
            LEFT JOIN categories c ON c.id = t.category AND IFNULL(c.tombstone, 0) = 0
            LEFT JOIN category_groups g ON g.id = c.cat_group AND IFNULL(g.tombstone, 0) = 0
            WHERE t.transferred_id IS NULL AND IFNULL(t.starting_balance_flag, 0) = 0"""  # noqa: S608 -- _ALIVE is a constant
    ).fetchall()
    if not rows:
        return ActualPreview(budget_name, None, 0, accounts, [], Decimal(0))
    last = max(r[0] for r in rows)
    end = _month_index(last)
    start = max(end - 11, min(_month_index(r[0]) for r in rows))
    months = end - start + 1
    spent: dict[str | None, int] = {}
    earned = 0
    for day, amount, group, is_income in rows:
        if _month_index(day) < start:
            continue
        if is_income:
            earned += amount
        else:
            spent[group] = spent.get(group, 0) - amount
    try:
        as_of = date(last // 10000, (last // 100) % 100, last % 100)
    except ValueError as e:
        msg = f"A transaction has an invalid date ({last})."
        raise ActualImportError(msg) from e
    return ActualPreview(
        budget_name=budget_name,
        as_of=as_of,
        months=months,
        accounts=accounts,
        spending=[GroupSpending(g, _average(total, months)) for g, total in spent.items()],
        income_monthly_average=_average(earned, months),
    )
