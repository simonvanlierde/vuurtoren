"""Read a Sure export: account balances and average monthly spending and income.

The export is the zip Sure saves under Settings, Exports (`Family::DataExporter`). Its
CSV files leave out what a budget needs (which rows are transfers, which the user
excluded, which accounts are disabled), so this reads `all.ndjson`, the full record Sure
writes beside them: one `{"type": ..., "data": ...}` object per line. The zip limits and
the deadline of `common.member_lines` hold, lines are read one at a time, and transactions
are summed per month as they come, so memory does not grow with the row count. Every
field is checked against the type Sure writes, so an odd record is refused with a reason,
never a crash.

Sure's conventions, which the file keeps:

- a positive transaction amount is money out, a negative one money in;
- a liability (Loan, CreditCard, OtherLiability) carries a positive balance for what is
  owed, which vuurtoren stores negative;
- decimals are strings ("12.5"), dates are "YYYY-MM-DD";
- a split parent is excluded and its `split_lines` carry the amounts.

Spending follows Sure's own budget rule (`Transaction::BUDGET_EXCLUDED_KINDS`): transfers,
card payments and one-off rows are left out, as are rows the user excluded and accounts
that are disabled or excluded from reports. An investment contribution is also left out:
Sure budgets it as an expense, but it is saving, which the plan models as the account.
"""

import json
import re
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from vuurtoren.domain import AccountKind
from vuurtoren.imports.common import (
    CENT,
    BudgetAccount,
    BudgetPreview,
    ExportFileError,
    GroupSpending,
    member_lines,
    month_start,
    suggested_kind,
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
_NDJSON = "all.ndjson"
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
_OPEN = frozenset({"active", "draft"})  # Account::VISIBLE_STATUSES
_NOT_SPENDING = frozenset({"funds_movement", "one_time", "cc_payment", "investment_contribution"})
_READ = frozenset({"Account", "Category", "Transaction"})
_TYPE = re.compile(rb'\{"type":"([A-Za-z]+)"')
_DECIMAL = re.compile(r"-?\d{1,15}(\.\d{1,4})?")  # Sure's decimal(19, 4), within domain.Amount
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_LIMIT = Decimal(10**13)  # domain.Amount's bound

type _Key = tuple[date, str, str | None, bool]
"""Month, account id, category id, and whether the rows brought money in."""


class _Totals:
    """What one pass over the file keeps: records by id, and sums per `_Key`."""

    def __init__(self) -> None:
        self.accounts: dict[str, dict[str, Any]] = {}
        self.parents: dict[str, str | None] = {}
        self.names: dict[str, str] = {}
        self.sums: dict[_Key, Decimal] = {}
        self.first: date | None = None
        self.last: date | None = None
        self.foreign: set[str] = set()

    def add(self, record: dict[str, Any]) -> None:
        kind, data = record.get("type"), record.get("data")
        if kind not in _READ:
            return
        if not isinstance(data, dict):
            msg = f"A {kind} record in {_NDJSON} is not an object."
            raise ExportFileError(msg)
        if kind == "Account":
            self._account(data)
        elif kind == "Category":
            id_ = _text(data, "id", kind)
            self.names[id_] = _text(data, "name", kind)
            self.parents[id_] = _text(data, "parent_id", kind, optional=True)
        else:
            self._transaction(data)

    def _account(self, data: dict[str, Any]) -> None:
        id_ = _text(data, "id", "Account")
        if id_ in self.accounts:
            msg = f"{_NDJSON} lists the account {id_[:40]!r} twice."
            raise ExportFileError(msg)
        self.accounts[id_] = data

    def _transaction(self, data: dict[str, Any]) -> None:
        day = _day(data)
        lines = data.get("split_lines")
        parts = lines if isinstance(lines, list) and lines else [data]
        account = _text(data, "account_id", "Transaction")
        _currency(data, "A transaction", self.foreign)
        self.first = day if self.first is None or day < self.first else self.first
        self.last = day if self.last is None or day > self.last else self.last
        for part in parts:
            if not isinstance(part, dict):
                msg = "A split line in a transaction is not an object."
                raise ExportFileError(msg)
            kind = _text(part, "kind", "Transaction", optional=True) or "standard"
            if part.get("excluded") is True or kind in _NOT_SPENDING:
                continue
            amount = _amount(part.get("amount"), "A transaction")
            category = _text(part, "category_id", "Transaction", optional=True)
            key = (month_start(day), account, category, amount < 0)
            self.sums[key] = self.sums.get(key, Decimal(0)) + amount


def read_sure_export(data: bytes, today: date | None = None) -> BudgetPreview:
    """Read an export zip's accounts, average monthly spending per category, and income.

    Spending is per top-level category, outflow net of refunds, over the accounts Sure
    reports on. A category whose rows bring in more than they take out over the window is
    income. Uncategorized outflows are spending and uncategorized inflows are reported
    apart, each on its own. The window is `common.window`'s: up to 12 complete calendar
    months before `today` (default: the real today). Each average is the window's total
    over its months, rounded to the cent.
    """
    totals = _Totals()
    for line in _lines(data):
        totals.add(line)
    return _preview(totals, today or date.today())  # noqa: DTZ011 -- a calendar day


def _lines(data: bytes) -> Iterator[dict[str, Any]]:
    """Each record Sure writes that this reads; the rest are skipped unparsed."""
    for raw in member_lines(data, _ALLOWED, _NDJSON, "Sure"):
        found = _TYPE.match(raw)
        if (found and found.group(1).decode() not in _READ) or not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError) as e:
            msg = f"{_NDJSON} has a line that is not JSON, or nests too deeply."
            raise ExportFileError(msg) from e
        if not isinstance(record, dict):
            msg = f"{_NDJSON} has a line that is not a record."
            raise ExportFileError(msg)
        yield record


def _text(data: dict[str, Any], field: str, record: str, *, optional: bool = False) -> Any:  # noqa: ANN401
    value = data.get(field)
    if isinstance(value, str) or (optional and value is None):
        return value
    msg = f"The {field} of a {record} record is not text."
    raise ExportFileError(msg)


def _amount(value: object, where: str) -> Decimal:
    if value is None:
        return Decimal(0)
    if not isinstance(value, str) or not _DECIMAL.fullmatch(value) or abs(Decimal(value)) > _LIMIT:
        msg = f"{where} has an amount Sure does not write ({str(value)[:40]!r})."
        raise ExportFileError(msg)
    return Decimal(value)


def _day(data: dict[str, Any]) -> date:
    value = data.get("date")
    try:
        if isinstance(value, str) and _DAY.fullmatch(value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    msg = f"A transaction has an invalid date ({str(value)[:40]!r})."
    raise ExportFileError(msg)


def _currency(data: dict[str, Any], where: str, seen: set[str]) -> None:
    code = data.get("currency") or ""
    if not isinstance(code, str) or (code and not _CURRENCY.fullmatch(code)):
        msg = f"{where} has an unknown currency ({str(code)[:40]!r})."
        raise ExportFileError(msg)
    if code and code != "EUR":
        seen.add(code)


def _accounts(totals: _Totals, foreign: set[str]) -> list[BudgetAccount]:
    out = []
    for id_, data in totals.accounts.items():
        name = _text(data, "name", "Account")
        type_ = _text(data, "accountable_type", "Account", optional=True)
        _currency(data, f"Account {name[:40]!r}", foreign)
        amount = _amount(data.get("balance"), f"Account {name[:40]!r}")
        balance = (-amount if type_ in _LIABILITIES else amount).quantize(CENT)
        out.append(
            BudgetAccount(
                id=id_,
                name=name,
                balance=balance,
                offbudget=False,
                closed=data.get("status", "active") not in _OPEN,
                kind=suggested_kind(_KINDS.get(type_ or ""), balance),
            )
        )
    return out


def _preview(totals: _Totals, today: date) -> BudgetPreview:
    accounts = _accounts(totals, totals.foreign)
    currency = ", ".join(sorted(totals.foreign)) or None
    days = [d for d in (totals.first, totals.last) if d is not None]
    span = window(days, today)
    if span is None:
        return BudgetPreview(None, None, None, 0, accounts, [], Decimal(0), Decimal(0), currency)
    first_month, last_month, months = span
    counted = {
        id_
        for id_, a in totals.accounts.items()
        if a.get("status", "active") in _OPEN and a.get("exclude_from_reports") is not True
    }
    net: dict[str | None, Decimal] = {}
    loose = Decimal(0)
    for (month, account, category, inflow), total in totals.sums.items():
        if account not in counted or not first_month <= month <= last_month:
            continue
        if category not in totals.names:
            # Uncategorized: money out is spending, money in is reported apart.
            if inflow:
                loose -= total
            else:
                net[None] = net.get(None, Decimal(0)) + total
            continue
        parent = totals.parents.get(category)
        group = totals.names.get(parent or category, totals.names[category])
        net[group] = net.get(group, Decimal(0)) + total

    def average(total: Decimal) -> Decimal:
        value = (total / months).quantize(CENT)
        if abs(value) > _LIMIT:
            msg = f"A monthly average is an amount past {_LIMIT:,} ({value:.0f})."
            raise ExportFileError(msg)
        return value

    return BudgetPreview(
        budget_name=None,
        first_month=first_month,
        last_month=last_month,
        months=months,
        accounts=accounts,
        spending=[GroupSpending(g, average(t)) for g, t in net.items() if t > 0],
        income_monthly_average=average(-sum((t for t in net.values() if t < 0), Decimal(0))),
        uncategorized_inflow_monthly_average=average(loose),
        currency=currency,
    )
