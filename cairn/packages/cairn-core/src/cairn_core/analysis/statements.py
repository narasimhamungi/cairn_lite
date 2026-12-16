"""The P&L by month and year to date, and the balance sheet, from mapped rows.

Amounts stay debit positive here; presentation flips them with each line's natural sign.
The P&L for a month is that month's movements, the year to date is the run's months, and
the balance sheet is every row up to the reporting month, opening balances included. An
account whose balance runs the wrong way for its line is shown on the other side.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType

from cairn_core.analysis.config import OPENING
from cairn_core.analysis.inputs import SourceRow
from cairn_core.analysis.reclassify import Reclassification, presented, reclassifications
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic
from cairn_core.mapping.validate import MappingLine

PROFIT = "PL.PROFIT"
NET_ASSETS = "BS.NET_ASSETS"
EQUITY = "BS.EQUITY"

Figures = Mapping[str, Decimal]


@dataclass(frozen=True, slots=True)
class Statements:
    months: tuple[str, ...]
    actual_pl: Mapping[str, Figures]
    budget_pl: Mapping[str, Figures]
    actual_ytd: Figures
    budget_ytd: Figures
    balance_sheet: Figures
    balance_check: Decimal
    reclassified: tuple[Reclassification, ...] = ()


def _codes(chart: StandardChart, statement: Statement) -> tuple[str, ...]:
    return tuple(line.code for line in chart.lines if line.statement is statement)


def _rolled(
    rows: Iterable[SourceRow],
    mapped: Mapping[tuple[str, str], str],
    chart: StandardChart,
    codes: Sequence[str],
) -> Figures:
    postings: dict[str, Decimal] = defaultdict(Decimal)
    with exact_arithmetic():
        for row in rows:
            line = mapped.get((row.ledger, row.account_code))
            if line is not None:
                postings[line] += row.amount
    totals = chart.rollup(postings)
    return MappingProxyType({code: totals[code] for code in codes})


def _balance_sheet(
    rows: Sequence[SourceRow], mapped: Mapping[tuple[str, str], str], chart: StandardChart
) -> tuple[Figures, tuple[Reclassification, ...]]:
    moved = reclassifications(rows, mapped, chart)
    return _rolled(rows, presented(mapped, moved), chart, _codes(chart, Statement.BS)), moved


def balance_totals(
    rows: Sequence[SourceRow], lines: Sequence[MappingLine], chart: StandardChart
) -> Figures:
    """The balance sheet over ``rows`` as the pack presents it, wrong-way balances moved."""
    mapped = {(line.ledger, line.account_code): line.line_code for line in lines}
    return _balance_sheet(rows, mapped, chart)[0]


def _by_month(
    rows: Sequence[SourceRow],
    mapped: Mapping[tuple[str, str], str],
    chart: StandardChart,
    months: Sequence[str],
) -> Mapping[str, Figures]:
    codes = _codes(chart, Statement.PL)
    return MappingProxyType(
        {
            month: _rolled((row for row in rows if row.period == month), mapped, chart, codes)
            for month in months
        }
    )


def build_statements(
    actuals: Sequence[SourceRow],
    budget: Sequence[SourceRow],
    lines: Sequence[MappingLine],
    chart: StandardChart,
    months: Sequence[str],
    reporting: str,
) -> Statements:
    """Roll mapped rows up the Standard Chart for each month, the year and the balance sheet."""
    run = tuple(months[: months.index(reporting) + 1])
    mapped = {(line.ledger, line.account_code): line.line_code for line in lines}
    pl_codes = _codes(chart, Statement.PL)
    in_year = [row for row in actuals if row.period in run]
    actual_ytd = _rolled(in_year, mapped, chart, pl_codes)
    budget_ytd = _rolled((row for row in budget if row.period in run), mapped, chart, pl_codes)
    held = [row for row in actuals if row.period == OPENING or row.period in run]
    balance_sheet, moved = _balance_sheet(held, mapped, chart)
    with exact_arithmetic():
        check = balance_sheet[NET_ASSETS] + balance_sheet[EQUITY] + actual_ytd[PROFIT]
    return Statements(
        months=run,
        actual_pl=_by_month(actuals, mapped, chart, run),
        budget_pl=_by_month(budget, mapped, chart, run),
        actual_ytd=actual_ytd,
        budget_ytd=budget_ytd,
        balance_sheet=balance_sheet,
        balance_check=check,
        reclassified=moved,
    )
