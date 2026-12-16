"""Blocking mapping validation and the before-and-after impact (07 section 5).

Blocking, so a run cannot use the mapping:
- there are no rows or no mapping lines to check;
- the same account appears twice for one entity and period, so it would count twice;
- an account with non-zero activity in any entity and period is unmapped (unmapped
  accounts block a run and are never dropped);
- an account is mapped more than once (EC-17), or to a total or an unknown line;
- the trial balance does not balance for an entity and period (EC-21);
- a mapped total differs from a supplied management P&L figure by more than the tolerance.

Flagged, not blocking: an account whose net amount runs against its line's natural sign, such
as a debit-heavy revenue account (EC-07). Someone has to look, but it can be right. A two-way
line, such as exchange gains and losses, is never flagged. The net is
taken across all the rows given, so a sign that flips between periods is not flagged.

An account is a ledger and a code, so two ledgers can reuse a code. All
amounts are debit-positive Decimals, including management figures, and are added exactly or
refused. Findings hold codes, periods and amounts, never account names.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final

from cairn_core.mapping.chart import ChartError, StandardChart, exact_arithmetic
from cairn_core.mapping.suggest import MappingError

UNMAPPED_LINE: Final = "UNMAPPED"
_ZERO: Final = Decimal(0)

type _Account = tuple[str, str]
"""An account's ledger and code."""


class FindingCode(StrEnum):
    NO_ROWS = "no_rows"
    NO_LINES = "no_lines"
    DUPLICATE_ROW = "duplicate_row"
    UNMAPPED_ACTIVITY = "unmapped_activity"
    DOUBLE_MAPPED = "double_mapped"
    UNKNOWN_LINE = "unknown_line"
    NOT_POSTABLE = "not_postable"
    TB_UNBALANCED = "tb_unbalanced"
    MANAGEMENT_PL_MISMATCH = "management_pl_mismatch"
    NATURAL_SIGN = "natural_sign"


_BLOCKING: Final = frozenset(FindingCode) - {FindingCode.NATURAL_SIGN}


def _check_amount(amount: object, what: str) -> None:
    if not isinstance(amount, Decimal) or not amount.is_finite():
        raise MappingError(f"{what}: amount must be a finite Decimal")


@dataclass(frozen=True, slots=True)
class TrialBalanceRow:
    """One account's debit-positive amount for an entity and period. Plans use it too."""

    entity: str
    period: str
    account_code: str
    amount: Decimal
    ledger: str = ""

    def __post_init__(self) -> None:
        _check_amount(self.amount, f"account {self.account_code}")

    @property
    def account(self) -> _Account:
        return (self.ledger, self.account_code)


@dataclass(frozen=True, slots=True)
class MappingLine:
    """An account's assignment to a Standard Chart line."""

    account_code: str
    line_code: str
    ledger: str = ""

    @property
    def account(self) -> _Account:
        return (self.ledger, self.account_code)


@dataclass(frozen=True, slots=True)
class ManagementFigure:
    """A figure from the management P&L, debit-positive, for one entity or all of them."""

    period: str
    line_code: str
    amount: Decimal
    entity: str | None = None

    def __post_init__(self) -> None:
        _check_amount(self.amount, f"figure for {self.line_code}")


@dataclass(frozen=True, slots=True)
class Finding:
    code: FindingCode
    blocks: bool
    ledger: str | None = None
    account_code: str | None = None
    line_code: str | None = None
    entity: str | None = None
    period: str | None = None
    amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class MappingValidation:
    findings: tuple[Finding, ...]

    @property
    def blocks(self) -> bool:
        return any(finding.blocks for finding in self.findings)


@dataclass(frozen=True, slots=True)
class LineImpact:
    line_code: str
    before: Decimal
    after: Decimal

    @property
    def change(self) -> Decimal:
        return self.after - self.before


def _finding(
    code: FindingCode,
    *,
    account: _Account | None = None,
    line_code: str | None = None,
    entity: str | None = None,
    period: str | None = None,
    amount: Decimal | None = None,
) -> Finding:
    ledger, account_code = account if account is not None else (None, None)
    return Finding(code, code in _BLOCKING, ledger, account_code, line_code, entity, period, amount)


def _line_findings(lines: Sequence[MappingLine], chart: StandardChart) -> list[Finding]:
    found = []
    counts = Counter(line.account for line in lines)
    for account in sorted(account for account, count in counts.items() if count > 1):
        found.append(_finding(FindingCode.DOUBLE_MAPPED, account=account))
    known = {item.code for item in chart.lines}
    for line in lines:
        if line.line_code not in known:
            code = FindingCode.UNKNOWN_LINE
        elif line.line_code not in chart.postable_codes:
            code = FindingCode.NOT_POSTABLE
        else:
            continue
        found.append(_finding(code, account=line.account, line_code=line.line_code))
    return found


def _duplicates(rows: Sequence[TrialBalanceRow]) -> list[Finding]:
    counts = Counter((item.account, item.entity, item.period) for item in rows)
    return [
        _finding(FindingCode.DUPLICATE_ROW, account=account, entity=entity, period=period)
        for (account, entity, period), count in sorted(counts.items())
        if count > 1
    ]


def _unmapped(rows: Sequence[TrialBalanceRow], mapped: set[_Account]) -> list[Finding]:
    found: dict[_Account, Finding] = {}
    for item in rows:
        if item.amount != 0 and item.account not in mapped and item.account not in found:
            found[item.account] = _finding(
                FindingCode.UNMAPPED_ACTIVITY,
                account=item.account,
                entity=item.entity,
                period=item.period,
                amount=item.amount,
            )
    return list(found.values())


def _balance(rows: Sequence[TrialBalanceRow]) -> list[Finding]:
    sums: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for item in rows:
        sums[(item.entity, item.period)] += item.amount
    return [
        _finding(FindingCode.TB_UNBALANCED, entity=entity, period=period, amount=total)
        for (entity, period), total in sorted(sums.items())
        if total != 0
    ]


def _signs(
    rows: Sequence[TrialBalanceRow], assigned: dict[_Account, str], chart: StandardChart
) -> list[Finding]:
    nets: dict[_Account, Decimal] = defaultdict(Decimal)
    for item in rows:
        nets[item.account] += item.amount
    found = []
    for account, net in nets.items():
        line_code = assigned.get(account)
        if net == 0 or line_code not in chart.postable_codes or chart.line(line_code).two_way:
            continue
        if (net > 0) != (chart.line(line_code).natural_sign > 0):
            found.append(
                _finding(FindingCode.NATURAL_SIGN, account=account, line_code=line_code, amount=net)
            )
    return found


def _postable_map(lines: Sequence[MappingLine], chart: StandardChart) -> dict[_Account, str]:
    assigned: dict[_Account, str] = {}
    for line in lines:
        if line.account in assigned:
            raise MappingError(f"account {line.account_code} is mapped more than once")
        if line.line_code not in chart.postable_codes:
            raise MappingError(f"{line.line_code} is not a postable line")
        assigned[line.account] = line.line_code
    return assigned


def _line_amounts(
    rows: Iterable[TrialBalanceRow], assigned: dict[_Account, str]
) -> tuple[dict[str, Decimal], Decimal]:
    amounts: dict[str, Decimal] = defaultdict(Decimal)
    unmapped = _ZERO
    for item in rows:
        line_code = assigned.get(item.account)
        if line_code is None:
            unmapped += item.amount
        else:
            amounts[line_code] += item.amount
    return dict(amounts), unmapped


def _in_scope(item: TrialBalanceRow, figure: ManagementFigure) -> bool:
    return item.period == figure.period and figure.entity in (None, item.entity)


def _management(
    rows: Sequence[TrialBalanceRow],
    assigned: dict[_Account, str],
    figures: Sequence[ManagementFigure],
    tolerance: Decimal,
    chart: StandardChart,
) -> list[Finding]:
    found = []
    rolled: dict[tuple[str, str | None], dict[str, Decimal]] = {}
    for figure in figures:
        try:
            chart.line(figure.line_code)
        except ChartError as error:
            raise MappingError(str(error)) from None
        scope = (figure.period, figure.entity)
        if scope not in rolled:
            scoped = [item for item in rows if _in_scope(item, figure)]
            rolled[scope] = chart.rollup(_line_amounts(scoped, assigned)[0])
        difference = rolled[scope][figure.line_code] - figure.amount
        if abs(difference) > tolerance:
            found.append(
                _finding(
                    FindingCode.MANAGEMENT_PL_MISMATCH,
                    line_code=figure.line_code,
                    entity=figure.entity,
                    period=figure.period,
                    amount=difference,
                )
            )
    return found


def _validate(
    rows: list[TrialBalanceRow],
    lines: list[MappingLine],
    chart: StandardChart,
    figures: list[ManagementFigure],
    tolerance: Decimal,
) -> MappingValidation:
    findings = []
    if not rows:
        findings.append(_finding(FindingCode.NO_ROWS))
    if not lines:
        findings.append(_finding(FindingCode.NO_LINES))
    findings += _duplicates(rows)
    findings += _line_findings(lines, chart)
    findings += _unmapped(rows, {line.account for line in lines})
    findings += _balance(rows)
    clean = not findings
    assigned = {line.account: line.line_code for line in lines}
    findings += _signs(rows, assigned, chart)
    if figures:
        if not clean:
            assigned = {
                account: line for account, line in assigned.items() if line in chart.postable_codes
            }
        findings += _management(rows, assigned, figures, tolerance, chart)
    return MappingValidation(tuple(findings))


def validate_mapping(
    rows: Iterable[TrialBalanceRow],
    lines: Iterable[MappingLine],
    chart: StandardChart,
    *,
    management: Iterable[ManagementFigure] = (),
    tolerance: Decimal = _ZERO,
) -> MappingValidation:
    """Check a mapping against the rows it will carry."""
    if not isinstance(tolerance, Decimal) or not tolerance.is_finite() or tolerance < 0:
        raise MappingError("tolerance must be a finite Decimal of zero or more")
    try:
        with exact_arithmetic():
            return _validate(list(rows), list(lines), chart, list(management), tolerance)
    except ChartError as error:
        raise MappingError(str(error)) from None


def impact_diff(
    rows: Iterable[TrialBalanceRow],
    before: Sequence[MappingLine],
    after: Sequence[MappingLine],
    chart: StandardChart,
) -> tuple[LineImpact, ...]:
    """Every chart line's amount under two mappings, plus an explicit unmapped bucket."""
    rows = list(rows)
    sides = []
    try:
        with exact_arithmetic():
            for lines in (before, after):
                amounts, unmapped = _line_amounts(rows, _postable_map(lines, chart))
                totals = chart.rollup(amounts)
                totals[UNMAPPED_LINE] = unmapped
                sides.append(totals)
    except ChartError as error:
        raise MappingError(str(error)) from None
    old, new = sides
    order = [*(line.code for line in chart.lines), UNMAPPED_LINE]
    return tuple(LineImpact(code, old[code], new[code]) for code in order)
