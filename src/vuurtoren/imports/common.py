"""What every budget-app import shares: the zip limits, the preview it returns, its window.

The file comes from the user, so it is a trust boundary: the size and member limits hold
before a byte is decompressed, and the uncompressed limit is counted while reading, not
taken from the zip's headers.
"""

import zipfile
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from vuurtoren.domain import AccountKind  # noqa: TC001 -- FastAPI reads the dataclass fields

if TYPE_CHECKING:
    from collections.abc import Iterable

MAX_COMPRESSED = 20 * 1024 * 1024
MAX_UNCOMPRESSED = 100 * 1024 * 1024
CENT = Decimal("0.01")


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


def read_members(
    data: bytes,
    allowed: frozenset[str],
    required: frozenset[str],
    app: str,
    optional: frozenset[str] = frozenset(),
) -> dict[str, bytearray]:
    """The `required` members, and those of `optional` it holds, by bare name.

    The zip may hold only `allowed` names, at its root or inside one folder, and must hold
    every name in `required`. Only the members returned are decompressed, after every
    limit has held.
    """
    if len(data) > MAX_COMPRESSED:
        msg = "The file is larger than 20 MiB."
        raise ExportFileError(msg)
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        msg = "The file is not a zip archive, or its directory is damaged."
        raise ExportFileError(msg) from e
    with zf:
        infos = _checked(zf, allowed, required, app)
        out: dict[str, bytearray] = {}
        budget = MAX_UNCOMPRESSED
        for info in infos:
            if PurePosixPath(info.filename).name not in required | optional:
                continue
            buf = bytearray()
            try:
                with zf.open(info) as f:
                    while chunk := f.read(1 << 20):
                        buf += chunk
                        if len(buf) > budget:
                            msg = "The zip unpacks to more than 100 MiB uncompressed."
                            raise ExportFileError(msg)
            except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as e:
                msg = f"The zip member {info.filename} cannot be read: {e}"
                raise ExportFileError(msg) from e
            budget -= len(buf)
            out[PurePosixPath(info.filename).name] = buf
    return out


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
