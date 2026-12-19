"""What every budget-app import shares: the zip limits, the preview it returns, its window.

The file comes from the user, so it is a trust boundary: the size and member limits hold
before a byte is decompressed, and the uncompressed limit is counted while reading, not
taken from the zip's headers.
"""

import time
import zipfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from vuurtoren.domain import AccountKind

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

MAX_COMPRESSED = 20 * 1024 * 1024
MAX_UNCOMPRESSED = 100 * 1024 * 1024
MAX_LINE = 1024 * 1024
"""Bytes in one line of a line-based member; a real record is far shorter."""
READ_SECONDS = 5
"""How long reading one export may take before it is refused."""
CENT = Decimal("0.01")
MONTH_LIMIT = Decimal(10**13)
"""domain.Amount's bound, so a month the preview lists is one the apply can store."""


class ExportFileError(ValueError):
    """The file is not a readable export of the app it was picked for; the message says why."""


@dataclass(frozen=True)
class BudgetAccount:
    """One account and its balance, in vuurtoren's sign: a debt is negative."""

    id: str
    name: str
    balance: Decimal
    offbudget: bool
    """Actual's off-budget flag; False for an app without one."""
    closed: bool
    kind: AccountKind | None
    """The kind the account most likely is; None when no kind fits, so it is skipped."""


@dataclass(frozen=True)
class GroupSpending:
    """A category group's average monthly spending, net of refunds."""

    group: str | None
    """None for outflows with no category."""
    monthly_average: Decimal


@dataclass(frozen=True)
class MonthSpending:
    """One month's spending over the groups the import brings in as flows, net of refunds."""

    month: date
    """The month's first day."""
    spending: Decimal


@dataclass(frozen=True)
class BudgetPreview:
    """What an export would bring in. Amounts are in the export's own currency."""

    budget_name: str | None
    first_month: date | None
    """First day of the first month averaged; None when no complete month has data."""
    last_month: date | None
    """First day of the last month averaged."""
    months: int
    """Complete calendar months averaged over: up to 12, fewer for a younger budget."""
    accounts: list[BudgetAccount]
    spending: list[GroupSpending]
    income_monthly_average: Decimal
    uncategorized_inflow_monthly_average: Decimal
    """Inflows with no category: neither income nor a refund, so the user decides."""
    currency: str | None = None
    """The currency codes other than EUR, comma-separated: amounts are not converted."""
    monthly_spending: list[MonthSpending] = field(default_factory=list)
    """Every month of the window, oldest first; they add up to the spending averaged."""


def _open(data: bytes) -> zipfile.ZipFile:
    if len(data) > MAX_COMPRESSED:
        msg = "The file is larger than 20 MiB."
        raise ExportFileError(msg)
    try:
        return zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        msg = "The file is not a zip archive, or its directory is damaged."
        raise ExportFileError(msg) from e


_UNREADABLE = (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError)


def read_members(
    data: bytes, allowed: frozenset[str], required: frozenset[str], app: str
) -> dict[str, bytearray]:
    """The `required` members by bare name, after every limit has held.

    The zip may hold only `allowed` names, at its root or inside one folder, and must hold
    every name in `required`. Only the members returned are decompressed.
    """
    with _open(data) as zf:
        infos = _checked(zf, allowed, required, app)
        out: dict[str, bytearray] = {}
        budget = MAX_UNCOMPRESSED
        for info in infos:
            if PurePosixPath(info.filename).name not in required:
                continue
            buf = bytearray()
            try:
                with zf.open(info) as f:
                    while chunk := f.read(1 << 20):
                        buf += chunk
                        if len(buf) > budget:
                            msg = "The zip unpacks to more than 100 MiB uncompressed."
                            raise ExportFileError(msg)
            except _UNREADABLE as e:
                msg = f"The zip member {info.filename} cannot be read: {e}"
                raise ExportFileError(msg) from e
            budget -= len(buf)
            out[PurePosixPath(info.filename).name] = buf
    return out


def member_lines(data: bytes, allowed: frozenset[str], name: str, app: str) -> Iterator[bytes]:
    """The lines of member `name`, decompressed one at a time.

    The zip limits of `read_members` hold, each line is at most `MAX_LINE` bytes, and the
    whole read stops at `READ_SECONDS`.
    """
    deadline = time.monotonic() + READ_SECONDS
    with _open(data) as zf:
        info = next(
            i
            for i in _checked(zf, allowed, frozenset({name}), app)
            if PurePosixPath(i.filename).name == name
        )
        budget = MAX_UNCOMPRESSED
        try:
            with zf.open(info) as f:
                while line := f.readline(MAX_LINE + 1):
                    budget -= len(line)
                    if budget < 0:
                        msg = "The zip unpacks to more than 100 MiB uncompressed."
                        raise ExportFileError(msg)
                    if len(line) > MAX_LINE:
                        msg = f"{name} has a line longer than 1 MiB."
                        raise ExportFileError(msg)
                    if time.monotonic() > deadline:
                        msg = f"Reading {name} took longer than {READ_SECONDS} s."
                        raise ExportFileError(msg)
                    yield line
        except _UNREADABLE as e:
            msg = f"The zip member {info.filename} cannot be read: {e}"
            raise ExportFileError(msg) from e


def suggested_kind(kind: AccountKind | None, balance: Decimal) -> AccountKind | None:
    """The kind a balance of this sign can be saved as: a debt is negative, nothing else is.

    An overdrawn bank account is then a debt and an overpaid credit card cash, which is
    what each is today, rather than a row the apply refuses.
    """
    if kind is None:
        return None
    if kind is AccountKind.DEBT and balance > 0:
        return AccountKind.CASH
    if kind is not AccountKind.DEBT and balance < 0:
        return AccountKind.DEBT
    return kind


def _checked(
    zf: zipfile.ZipFile, allowed: frozenset[str], required: frozenset[str], app: str
) -> list[zipfile.ZipInfo]:
    """The zip's files, once their count, paths and names fit the export."""
    infos = [i for i in zf.infolist() if not i.is_dir()]
    folders = {PurePosixPath(i.filename) for i in zf.infolist() if i.is_dir()}
    if len(infos) > len(allowed) or len(folders) > 1:
        msg = f"The zip holds more members than a {app} export."
        raise ExportFileError(msg)
    paths = [PurePosixPath(i.filename) for i in infos]
    if any("\\" in i.filename for i in zf.infolist()) or any(
        p.is_absolute() or ".." in p.parts or len(p.parts) > 2 for p in [*paths, *folders]
    ):
        msg = "A zip member has a path outside the export folder."
        raise ExportFileError(msg)
    names = {p.name for p in paths}
    if (
        len(names) < len(paths)
        or not required <= names <= allowed
        or len({p.parent for p in paths} | folders) > 1
    ):
        msg = f"The zip must hold {' and '.join(sorted(required))}, as {app} exports them."
        raise ExportFileError(msg)
    return infos


def month_start(d: date, shift: int = 0) -> date:
    """The first day of `d`'s month, `shift` months on."""
    index = d.year * 12 + d.month - 1 + shift
    try:
        return date(index // 12, index % 12 + 1, 1)
    except ValueError as e:
        msg = f"A transaction date is too close to the calendar's edge ({d})."
        raise ExportFileError(msg) from e


def window(days: Iterable[date], today: date) -> tuple[date, date, int] | None:
    """First and last month averaged and their count: up to 12 complete calendar months.

    A month is complete once it has ended; the data's first month counts only if it has a
    row on the 1st. None when no complete month has data.
    """
    days = list(days)
    if not days:
        return None
    first = min(days)
    last_month = min(month_start(max(days)), month_start(today, -1))
    first_month = max(month_start(first, 0 if first.day == 1 else 1), month_start(last_month, -11))
    months = (last_month.year - first_month.year) * 12 + last_month.month - first_month.month + 1
    return (first_month, last_month, months) if months >= 1 else None


def monthly_spending(
    nets: dict[tuple[date, str | None], Decimal],
    spending: list[GroupSpending],
    first_month: date,
    months: int,
) -> list[MonthSpending]:
    """Each month's net spending, keyed (month, group), over the groups that spent on average.

    Those are the groups the client turns into expense flows, so the months average to
    what the import brings in. A month with nothing spent is 0, not missing.
    """
    kept = {g.group for g in spending if g.monthly_average > 0}
    totals = {month_start(first_month, i): Decimal(0) for i in range(months)}
    for (month, group), net in nets.items():
        if group in kept and month in totals:
            totals[month] += net
    if any(abs(total) > MONTH_LIMIT for total in totals.values()):
        msg = f"A month's spending is an amount past {MONTH_LIMIT:,}."
        raise ExportFileError(msg)
    return [MonthSpending(month, total.quantize(CENT)) for month, total in totals.items()]
