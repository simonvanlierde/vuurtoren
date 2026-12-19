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
that are disabled or excluded from reports. Two kinds Sure budgets as expenses are left out
too, because the plan models each as an account: an investment contribution is saving, and
a loan payment is what the engine already pays on an imported debt.
"""

import json
import re
from dataclasses import dataclass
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
    monthly_spending,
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
_NOT_SPENDING = frozenset(
    {"funds_movement", "one_time", "cc_payment", "investment_contribution", "loan_payment"}
)
_READ = frozenset({"Account", "Category", "Transaction"})
_TYPE = re.compile(rb'\{"type":"([A-Za-z]+)"')
_DECIMAL = re.compile(r"-?\d{1,15}(\.\d{1,4})?")  # Sure's decimal(19, 4), within domain.Amount
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURRENCY = re.compile(r"[A-Z]{3}")
_LIMIT = Decimal(10**13)  # domain.Amount's bound

type _Key = tuple[date, str, str | None, bool]
"""Month, account id, category id, and whether the rows brought money in."""


@dataclass(frozen=True)
class _Account:
    """The fields of an Account record that the preview reads."""

    name: str
    type: str | None
    balance: Decimal
    currency: str
    open: bool
    """Active or draft: shown in Sure and imported by default."""
    reported: bool
    """Open and not excluded from reports: its rows count toward spending."""


class _Totals:
    """What one pass over the file keeps: the records it needs, and sums per `_Key`."""

    def __init__(self) -> None:
        self.accounts: dict[str, _Account] = {}
        self.parents: dict[str, str | None] = {}
        self.names: dict[str, str] = {}
        self.sums: dict[_Key, Decimal] = {}
        self.spans: dict[str, tuple[date, date]] = {}
        """First and last day with a counted row, per account."""
        self.currencies: dict[tuple[str, date], set[str]] = {}
        """Codes of counted rows, per account and month."""

    def add(self, record: dict[str, Any]) -> None:
        kind = _text(record, "type", "line", optional=True)
        if kind not in _READ:
            return
        data = record.get("data")
        if not isinstance(data, dict):
            msg = f"The data of an {_NDJSON} {kind} record is not an object."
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
        name = _text(data, "name", "Account")
        where = f"Account {name[:40]!r}"
        excluded = data.get("exclude_from_reports")
        if excluded is not None and not isinstance(excluded, bool):
            msg = f"{where} has an exclude_from_reports that is not true or false."
            raise ExportFileError(msg)
        is_open = (_text(data, "status", "Account", optional=True) or "active") in _OPEN
        self.accounts[id_] = _Account(
            name=name,
            type=_text(data, "accountable_type", "Account", optional=True),
            balance=_amount(data.get("balance"), where),
            currency=_currency(data, where),
            open=is_open,
            reported=is_open and not excluded,
        )

    def _transaction(self, data: dict[str, Any]) -> None:
        day = _day(data)
        lines = data.get("split_lines")
        parts = lines if isinstance(lines, list) and lines else [data]
        account = _text(data, "account_id", "Transaction")
        code = _currency(data, "A transaction")
        for part in parts:
            if not isinstance(part, dict):
                msg = "A split line in a transaction is not an object."
                raise ExportFileError(msg)
            kind = _text(part, "kind", "Transaction", optional=True) or "standard"
            excluded = part.get("excluded")
            if excluded is not None and not isinstance(excluded, bool):
                msg = "A transaction has an excluded that is not true or false."
                raise ExportFileError(msg)
            if part.get("amount") is None:
                msg = "A transaction has no amount."
                raise ExportFileError(msg)
            amount = _amount(part.get("amount"), "A transaction")
            if excluded or kind in _NOT_SPENDING:
                continue
            category = _text(part, "category_id", "Transaction", optional=True)
            key = (month_start(day), account, category, amount < 0)
            self.sums[key] = self.sums.get(key, Decimal(0)) + amount
            first, last = self.spans.get(account, (day, day))
            self.spans[account] = (min(first, day), max(last, day))
            self.currencies.setdefault((account, key[0]), set()).add(code)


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
    if optional and value is None:
        return value
    if isinstance(value, str):
        try:
            value.encode()  # a lone surrogate from a JSON escape cannot be sent back
        except UnicodeEncodeError:
            pass
        else:
            return value
    msg = f"The {field} of an {_NDJSON} {record} record is not text."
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


def _currency(data: dict[str, Any], where: str) -> str:
    """The record's currency code, EUR when it names none."""
    code = data.get("currency") or "EUR"
    if not isinstance(code, str) or not _CURRENCY.fullmatch(code):
        msg = f"{where} has an unknown currency ({str(code)[:40]!r})."
        raise ExportFileError(msg)
    return code


def _accounts(totals: _Totals) -> list[BudgetAccount]:
    out = []
    for id_, a in totals.accounts.items():
        balance = (-a.balance if a.type in _LIABILITIES else a.balance).quantize(CENT)
        out.append(
            BudgetAccount(
                id=id_,
                name=a.name,
                balance=balance,
                offbudget=False,
                closed=not a.open,
                kind=suggested_kind(_KINDS.get(a.type or ""), balance),
            )
        )
    return out


def _preview(totals: _Totals, today: date) -> BudgetPreview:
    accounts = _accounts(totals)
    counted = {id_ for id_, a in totals.accounts.items() if a.reported}
    codes = {a.currency for a in totals.accounts.values() if a.open}
    days = [day for id_ in counted if id_ in totals.spans for day in totals.spans[id_]]
    span = window(days, today)
    if span is None:
        currency = ", ".join(sorted(codes - {"EUR"})) or None
        return BudgetPreview(None, None, None, 0, accounts, [], Decimal(0), Decimal(0), currency)
    first_month, last_month, months = span
    for (account, month), found in totals.currencies.items():
        if account in counted and first_month <= month <= last_month:
            codes |= found
    currency = ", ".join(sorted(codes - {"EUR"})) or None
    net: dict[str | None, Decimal] = {}
    by_month: dict[tuple[date, str | None], Decimal] = {}
    loose = Decimal(0)
    for (month, account, category, inflow), total in totals.sums.items():
        if account not in counted or not first_month <= month <= last_month:
            continue
        if category not in totals.names:
            # Uncategorized: money out is spending, money in is reported apart.
            if inflow:
                loose -= total
                continue
            group = None
        else:
            parent = totals.parents.get(category)
            group = totals.names.get(parent or category, totals.names[category])
        net[group] = net.get(group, Decimal(0)) + total
        by_month[month, group] = by_month.get((month, group), Decimal(0)) + total

    def average(total: Decimal) -> Decimal:
        value = (total / months).quantize(CENT)
        if abs(value) > _LIMIT:
            msg = f"A monthly average is an amount past {_LIMIT:,} ({value:.0f})."
            raise ExportFileError(msg)
        return value

    spending = [GroupSpending(g, average(t)) for g, t in net.items() if t > 0]
    return BudgetPreview(
        budget_name=None,
        first_month=first_month,
        last_month=last_month,
        months=months,
        accounts=accounts,
        spending=spending,
        income_monthly_average=average(-sum((t for t in net.values() if t < 0), Decimal(0))),
        uncategorized_inflow_monthly_average=average(loose),
        currency=currency,
        monthly_spending=monthly_spending(by_month, spending, first_month, months),
    )
