"""Management adjustments and the check against management figures.

**Adjustments** are journals a preparer makes on top of the ledger, such as an accrual the
ledger missed. Each names a Standard Chart line, a period and a debit-positive amount, with a
reason, evidence, the preparer and a different approver. The adjustments for each period must
add up to zero, as any journal does. They are kept apart from the source actuals: the pack
shows the ledger figure, the adjustments and the reported figure side by side.

**Management figures** are the figures management already reported, such as the board pack's
revenue. Each names a line, a period (a month, ``YTD`` or, for balance sheet lines, the
reporting month) and the amount **as the pack presents it**, so revenue is positive. Every one
must agree with the reported figure within ``materiality.management_tolerance``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from cairn_core.analysis.config import ADJUSTMENT_LEDGER, RunConfig
from cairn_core.analysis.inputs import SourceRow
from cairn_core.analysis.packs import PackCheck, PackFinding, finding
from cairn_core.analysis.statements import Statements
from cairn_core.analysis.tables import amount_cell, read_rows, require
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic
from cairn_core.mapping.validate import MappingLine

YTD: Final = "YTD"
ADJUSTMENT_COLUMNS: Final = (
    "line_code",
    "period",
    "amount",
    "reason",
    "evidence",
    "prepared_by",
    "approved_by",
)
MANAGEMENT_COLUMNS: Final = ("line_code", "period", "amount")


@dataclass(frozen=True, slots=True)
class Adjustment:
    row: int
    line_code: str
    period: str
    amount: Decimal
    reason: str = field(repr=False)
    evidence: str = field(repr=False)
    prepared_by: str
    approved_by: str

    @property
    def account_code(self) -> str:
        """The account the adjustment posts to, one per adjustment, on its own ledger."""
        return f"ADJ{self.row}"


@dataclass(frozen=True, slots=True)
class ManagementFigure:
    row: int
    line_code: str
    period: str
    amount: Decimal


def load_adjustments(path: Path) -> tuple[Adjustment, ...]:
    found = []
    for number, row in read_rows(path, ADJUSTMENT_COLUMNS):
        require(row, ADJUSTMENT_COLUMNS, path, number)
        found.append(
            Adjustment(
                number,
                row["line_code"],
                row["period"],
                amount_cell(row, "amount", path, number),
                row["reason"],
                row["evidence"],
                row["prepared_by"],
                row["approved_by"],
            )
        )
    return tuple(found)


def load_management(path: Path) -> tuple[ManagementFigure, ...]:
    found = []
    for number, row in read_rows(path, MANAGEMENT_COLUMNS):
        require(row, MANAGEMENT_COLUMNS, path, number)
        amount = amount_cell(row, "amount", path, number)
        found.append(ManagementFigure(number, row["line_code"], row["period"].upper(), amount))
    return tuple(found)


def _person(name: str) -> str:
    return "".join(name.split()).casefold()


def _where(
    row: int, line_code: str, period: str, codes: Collection[str], periods: Collection[str]
) -> dict[str, Any]:
    """Where a finding points. A cell is named only when it is a known code or period, so
    free text written in the wrong column never reaches a finding or ``results.json``."""
    where: dict[str, Any] = {"row": row}
    if line_code in codes:
        where["line_code"] = line_code
    if period in periods:
        where["period"] = period
    return where


def adjustment_findings(
    adjustments: Sequence[Adjustment], config: RunConfig, chart: StandardChart
) -> list[PackFinding]:
    """Each adjustment must post to a real line, in the run, approved by someone else."""
    found = []
    totals: dict[str, Decimal] = defaultdict(Decimal)
    codes = {line.code for line in chart.lines}
    for item in adjustments:
        where = _where(item.row, item.line_code, item.period, codes, config.months)
        if item.line_code not in chart.postable_codes:
            found.append(finding(PackCheck.ADJUSTMENTS, "adjustment_bad_line", **where))
        if _person(item.prepared_by) == _person(item.approved_by):
            found.append(finding(PackCheck.ADJUSTMENTS, "adjustment_same_person", **where))
        if item.period not in config.months:
            found.append(finding(PackCheck.ADJUSTMENTS, "adjustment_bad_period", **where))
            continue
        with exact_arithmetic():
            totals[item.period] += item.amount
    found.extend(
        finding(PackCheck.ADJUSTMENTS, "adjustment_unbalanced", period=period, amount=total)
        for period, total in sorted(totals.items())
        if total != 0
    )
    return found


def adjustment_postings(
    adjustments: Sequence[Adjustment], entity: str
) -> tuple[tuple[SourceRow, ...], tuple[MappingLine, ...]]:
    """The adjustments as rows on their own ledger, each mapped to the line it names."""
    rows = tuple(
        SourceRow(ADJUSTMENT_LEDGER, entity, item.period, item.account_code, "", item.amount)
        for item in adjustments
    )
    lines = tuple(
        MappingLine(item.account_code, item.line_code, ADJUSTMENT_LEDGER) for item in adjustments
    )
    return rows, lines


def _reported(
    figure: ManagementFigure, statements: Statements, chart: StandardChart, reporting: str
) -> Decimal | None:
    """The figure the pack reports for this line and period, debit positive, or None."""
    line = chart.line(figure.line_code)
    if line.statement is Statement.BS:
        return statements.balance_sheet[line.code] if figure.period == reporting else None
    if figure.period == YTD:
        return statements.actual_ytd[line.code]
    month = statements.actual_pl.get(figure.period)
    return None if month is None else month[line.code]


def management_findings(
    figures: Sequence[ManagementFigure], statements: Statements, config: RunConfig,
    chart: StandardChart,
) -> list[PackFinding]:  # fmt: skip
    """Every management figure against the figure this pack reports."""
    found = []
    codes = {line.code for line in chart.lines}
    periods = {*config.months, YTD}
    for figure in figures:
        where = _where(figure.row, figure.line_code, figure.period, codes, periods)
        if figure.line_code not in codes:
            found.append(finding(PackCheck.MANAGEMENT, "management_bad_row", **where))
            continue
        reported = _reported(figure, statements, chart, config.reporting)
        if reported is None:
            found.append(finding(PackCheck.MANAGEMENT, "management_bad_row", **where))
            continue
        line = chart.line(figure.line_code)
        with exact_arithmetic():
            difference = reported * line.natural_sign - figure.amount
        if abs(difference) > config.management_tolerance:
            code = (
                "management_bs_mismatch" if line.statement is Statement.BS
                else "management_pl_mismatch"
            )  # fmt: skip
            found.append(finding(PackCheck.MANAGEMENT, code, amount=difference, **where))
    return found


@dataclass(frozen=True, slots=True)
class Reconciled:
    """One adjusted line: the ledger figure, the adjustments and the figure reported.

    Amounts are as the pack presents them, so revenue is positive. P&L lines are year to
    date; balance sheet lines are at the reporting month.
    """

    line_code: str
    ledger: Decimal
    adjustment: Decimal
    reported: Decimal


def reconciliation(
    effect: Mapping[str, Decimal], statements: Statements, chart: StandardChart
) -> tuple[Reconciled, ...]:
    found = []
    with exact_arithmetic():
        for code, amount in effect.items():
            line = chart.line(code)
            figures = (
                statements.balance_sheet if line.statement is Statement.BS
                else statements.actual_ytd
            )  # fmt: skip
            sign = line.natural_sign
            reported = figures[code]
            found.append(
                Reconciled(code, (reported - amount) * sign, amount * sign, reported * sign)
            )
    return tuple(found)
