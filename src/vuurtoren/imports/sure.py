"""Read a Sure export: account balances and average monthly spending and income.

The export is the zip Sure saves under Settings, Exports (`Family::DataExporter`): CSV
files plus `all.ndjson`. This reads `accounts.csv`, `transactions.csv` and, when present,
`categories.csv`; the zip limits of `common.read_members` hold, and only those three are
decompressed. Every cell is parsed to the type Sure writes, so an odd row is refused with
a reason, never a crash.

Sure's conventions, which the CSV keeps:

- a positive transaction amount is money out, a negative one money in;
- a liability (Loan, CreditCard, OtherLiability) carries a positive balance for what is
  owed, which vuurtoren stores negative;
- a category has at most one parent, named in `categories.csv`.

transactions.csv does not say which rows are transfers. Sure leaves a transfer's two rows
uncategorized, one out and one in, so uncategorized rows are netted over the window: a
transfer between two accounts in the export cancels. What is left is spending when money
went out on balance, and an uncategorized inflow otherwise. Sure's own reports also leave
out rows the user excluded, which the CSV does not mark.
"""

import csv
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING

from vuurtoren.domain import AccountKind
from vuurtoren.imports.common import (
    CENT,
    BudgetAccount,
    BudgetPreview,
    ExportFileError,
    GroupSpending,
    month_start,
    read_members,
    window,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

# Every file Sure has written into the export, older versions included.
_ALLOWED = frozenset(
    {
        "version.txt",
        "accounts.csv",
        "transactions.csv",
        "trades.csv",
        "categories.csv",
        "merchants.csv",
        "rules.csv",
        "attachments.json",
        "all.ndjson",
    }
)
_REQUIRED = frozenset({"accounts.csv", "transactions.csv"})
_KINDS = {
    "Depository": AccountKind.CASH,
    "Investment": AccountKind.EQUITY,
    "Crypto": AccountKind.EQUITY,
    "Property": AccountKind.REAL_ESTATE,
    "Loan": AccountKind.DEBT,
    "CreditCard": AccountKind.DEBT,
    "OtherLiability": AccountKind.DEBT,
}
_LIABILITIES = frozenset({"Loan", "CreditCard", "OtherLiability"})
_LIMIT = Decimal(10**13)  # domain.Amount's bound
_BASIS_POINT = Decimal("0.0001")  # Sure's decimal(19, 4)
_CURRENCY = re.compile(r"[A-Z]{3}")


def read_sure_export(data: bytes, today: date | None = None) -> BudgetPreview:
    """Read an export zip's accounts, average monthly spending per category, and income.

    Spending is per top-level category, outflow net of refunds, over every account. A
    category whose rows bring in more than they take out over the window is income. The
    window is `common.window`'s: up to 12 complete calendar months before `today`
    (default: the real today). Each average is the window's total over its months,
    rounded to the cent.
    """
    members = read_members(
        data, _ALLOWED, _REQUIRED, "Sure", optional=frozenset({"categories.csv"})
    )
    return _read(members, today or date.today())  # noqa: DTZ011 -- a calendar day


def _rows(
    members: dict[str, bytearray], name: str, columns: tuple[str, ...]
) -> Iterator[list[str]]:
    """Each data row's `columns`, by header name; a member that is absent has no rows."""
    if name not in members:
        return
    try:
        text = members.pop(name).decode("utf-8-sig")
    except UnicodeDecodeError as e:
        msg = f"{name} is not UTF-8 text."
        raise ExportFileError(msg) from e
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        header = next(reader, [])
        missing = [c for c in columns if c not in header]
        if missing:
            msg = f"{name} lacks the column {', '.join(missing)}, so it is not a Sure export."
            raise ExportFileError(msg)
        index = [header.index(c) for c in columns]
        for row in reader:
            if not row:
                continue
            if len(row) != len(header):
                msg = f"{name} line {reader.line_num} has {len(row)} columns, not {len(header)}."
                raise ExportFileError(msg)
            yield [row[i] for i in index]
    except csv.Error as e:
        msg = f"{name} is not valid CSV (line {reader.line_num}: {e})."
        raise ExportFileError(msg) from e


def _amount(text: str, where: str) -> Decimal:
    try:
        value = Decimal(text.strip() or "0")
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite() or abs(value) > _LIMIT:
        msg = f"{where} has an amount Sure does not write ({text[:40]!r})."
        raise ExportFileError(msg)
    return value.quantize(_BASIS_POINT)


def _currency(text: str, where: str, seen: set[str]) -> None:
    code = text.strip().upper()
    if code and not _CURRENCY.fullmatch(code):
        msg = f"{where} has an unknown currency ({text[:40]!r})."
        raise ExportFileError(msg)
    if code and code != "EUR":
        seen.add(code)


def _accounts(members: dict[str, bytearray], foreign: set[str]) -> list[BudgetAccount]:
    accounts: list[BudgetAccount] = []
    ids: set[str] = set()
    for id_, name, type_, balance, currency in _rows(
        members, "accounts.csv", ("id", "name", "type", "balance", "currency")
    ):
        if id_ in ids:
            msg = f"accounts.csv lists the account {id_[:40]!r} twice."
            raise ExportFileError(msg)
        ids.add(id_)
        _currency(currency, f"Account {name[:40]!r}", foreign)
        amount = _amount(balance, f"Account {name[:40]!r}")
        accounts.append(
            BudgetAccount(
                id=id_,
                name=name,
                balance=(-amount if type_ in _LIABILITIES else amount).quantize(CENT),
                offbudget=False,
                closed=False,
                kind=_KINDS.get(type_),
            )
        )
    return accounts


def _read(members: dict[str, bytearray], today: date) -> BudgetPreview:
    foreign: set[str] = set()
    accounts = _accounts(members, foreign)
    parents = {
        name: parent
        for name, parent in _rows(members, "categories.csv", ("name", "parent_category"))
        if parent
    }
    rows: list[tuple[date, Decimal, str | None]] = []
    for day, amount, category, currency in _rows(
        members, "transactions.csv", ("date", "amount", "category", "currency")
    ):
        if not day:
            continue
        try:
            when = date.fromisoformat(day)
        except ValueError as e:
            msg = f"A transaction has an invalid date ({day[:40]!r})."
            raise ExportFileError(msg) from e
        _currency(currency, "A transaction", foreign)
        rows.append(
            (when, _amount(amount, "A transaction"), parents.get(category, category) or None)
        )
    currency = ", ".join(sorted(foreign)) or None
    span = window((r[0] for r in rows), today)
    if span is None:
        return BudgetPreview(None, None, None, 0, accounts, [], Decimal(0), Decimal(0), currency)
    first_month, last_month, months = span
    end = month_start(last_month, 1)
    net: dict[str | None, Decimal] = {}
    for day, amount, group in rows:
        if first_month <= day < end:
            net[group] = net.get(group, Decimal(0)) + amount
    # Transfers are uncategorized pairs that cancel; see the module docstring.
    loose = net.pop(None, Decimal(0))
    if loose > 0:
        net[None] = loose

    def average(total: Decimal) -> Decimal:
        return (total / months).quantize(CENT)

    return BudgetPreview(
        budget_name=None,
        first_month=first_month,
        last_month=last_month,
        months=months,
        accounts=accounts,
        spending=[GroupSpending(g, average(t)) for g, t in net.items() if t >= 0],
        income_monthly_average=average(-sum((t for t in net.values() if t < 0), Decimal(0))),
        uncategorized_inflow_monthly_average=average(max(-loose, Decimal(0))),
        currency=currency,
    )
