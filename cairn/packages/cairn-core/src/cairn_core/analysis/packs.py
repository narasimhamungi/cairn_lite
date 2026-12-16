"""Validation packs: the checks a run must pass before its figures are shown.

Each check gives findings. A blocking finding stops the run: the pack then shows the findings
and no figures. Findings hold codes, periods and amounts, never account names, and
every message is fixed text.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from cairn_core.analysis.config import OPENING, RunConfig
from cairn_core.analysis.inputs import LoadedFile, SourceRow
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic
from cairn_core.mapping.validate import (
    Finding,
    FindingCode,
    MappingLine,
    TrialBalanceRow,
    validate_mapping,
)


class PackCheck(StrEnum):
    FILE_READ = "file_read"
    CONTROL_TOTAL = "control_total"
    PERIOD_COVERAGE = "period_coverage"
    ACCOUNTING_IDENTITY = "accounting_identity"
    MAPPING_COMPLETENESS = "mapping_completeness"
    PLAN_ALIGNMENT = "plan_alignment"
    FOUR_EYES = "four_eyes"
    ROLL_FORWARD = "roll_forward"
    BUDGET_LOCK = "budget_lock"
    ADJUSTMENTS = "adjustments"
    MANAGEMENT = "management"
    PREVIOUS_RUN = "previous_run"
    NARRATIVE = "narrative"


MESSAGES: Final = {
    "file_refused": "Cairn could not read this file.",
    "role_unconfirmed": "No column was confirmed for a required role. Name it in run.toml.",
    "bad_amount": "A cell is not an amount.",
    "bad_period": "A period is not a month Cairn can read.",
    "missing_code": "A row has an amount but no account code.",
    "control_rows_mismatch": "The file does not have the number of rows run.toml expects.",
    "control_debits_mismatch": "The file's debits do not add up to the total run.toml expects.",
    "missing_month": "A month in the run has no rows.",
    "period_outside_year": "A row is for a period outside the financial year.",
    "after_reporting": "Rows after the reporting month were left out of this run.",
    "between_periods": "A row is dated between the run's period ends, so it is in no period.",
    "no_rows": "There are no trial balance rows to check.",
    "no_lines": "There is no mapping to check.",
    "duplicate_row": "An account appears more than once in the same period.",
    "sign_convention": (
        "Revenue is a net debit or costs are a net credit, so this file's signs look reversed."
        " Cairn reads debits as positive: enter revenue as negative and costs as positive."
    ),
    "looks_cumulative": (
        "Most profit and loss accounts grow every month, so these look like year-to-date"
        " balances, not monthly movements. Export movements, or set movements = true for"
        " this file in run.toml if they are right."
    ),
    "tb_unbalanced": "Debits and credits do not balance for this period.",
    "unmapped_activity": "An account with activity is not mapped to a line.",
    "double_mapped": "An account is mapped to more than one line.",
    "unknown_line": "An account is mapped to a line that is not in the Standard Chart.",
    "not_postable": "An account is mapped to a total line, which cannot hold postings.",
    "natural_sign": "An account runs the opposite way to the line it is mapped to.",
    "reclassified": (
        "This account's balance runs the wrong way for its line, so the balance sheet"
        " shows it under the line named here."
    ),
    "management_pl_mismatch": "The P&L does not agree with the management figures.",
    "management_bs_mismatch": "The balance sheet does not agree with the management figures.",
    "management_bad_row": "A management figure names a line or period this run does not have.",
    "rollforward_mismatch": "Opening balance plus movements does not equal the closing balance.",
    "opening_on_pl": "A profit and loss account has an opening balance.",
    "budget_changed": "The budget file is not the one that was locked.",
    "adjustment_bad_line": "An adjustment names a line that cannot hold postings.",
    "adjustment_bad_period": "An adjustment is for a period outside this run.",
    "adjustment_same_person": "An adjustment was prepared and approved by the same person.",
    "adjustment_unbalanced": "The adjustments for this period do not add up to zero.",
    "layout_changed": "This file's columns are not laid out as they were in the previous run.",
    "new_account": "An account appears that was not in the previous run.",
    "account_gone": "An account in the previous run is not in this one.",
    "mapping_changed": "An account is mapped to a different line than in the previous run.",
    "restated_month": "A month's figure has changed since the previous run reported it.",
    "restated_balance": "A balance has changed since the previous run reported it.",
    "opening_mismatch": "An opening balance does not agree with the previous year's closing.",
    "decision_unknown_account": "A reviewer decision names an account that is not in the data.",
    "decision_duplicate": "An account has more than one reviewer decision.",
    "type_unread": "Some account types are not ones Cairn can read, so they were not used.",
    "line_against_type": "An account is mapped to a line its own account type does not allow.",
    "budget_unmapped": "A budgeted account is not mapped to a line.",
    "budget_on_balance_sheet": "A budgeted account is mapped to a balance sheet line.",
    "same_person": "The preparer and the approver are the same person.",
    "self_reviewed": (
        "The preparer approved their own mapping under a waiver of SOD-03, because nobody "
        "else could."
    ),
    "balance_check": "Net assets do not agree with equity plus the profit for the year.",
    "edit_unused": (
        "A reviewer reworded the sentence about this line, but this version of the pack has no"
        " sentence about it, so the wording was not used."
    ),
}
_IDENTITY_CODES: Final = frozenset(
    {FindingCode.NO_ROWS, FindingCode.DUPLICATE_ROW, FindingCode.TB_UNBALANCED}
)


@dataclass(frozen=True, slots=True)
class PackFinding:
    check: PackCheck
    code: str
    blocks: bool
    message: str
    ledger: str | None = None
    account_code: str | None = None
    entity: str | None = None
    period: str | None = None
    amount: Decimal | None = None
    row: int | None = None
    column: str | None = None
    line_code: str | None = None


def finding(check: PackCheck, code: str, *, blocks: bool = True, **where: object) -> PackFinding:
    """A finding with its fixed message."""
    return PackFinding(check, code, blocks, MESSAGES[code], **where)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class PackReport:
    findings: tuple[PackFinding, ...]

    @property
    def blocks(self) -> bool:
        return any(item.blocks for item in self.findings)

    def for_check(self, check: PackCheck) -> tuple[PackFinding, ...]:
        return tuple(item for item in self.findings if item.check is check)


def financial_year(config: RunConfig) -> tuple[str, ...]:
    """The twelve months that start with the run's first month."""
    year, month = int(config.months[0][:4]), int(config.months[0][5:])
    months = []
    for _ in range(12):
        months.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return tuple(months)


def in_run(row: SourceRow, config: RunConfig) -> bool:
    """Whether a row counts in this run: opening balances and the run's months."""
    return row.period == OPENING or row.period in config.months


def _where(loaded: LoadedFile) -> dict[str, Any]:
    return {"ledger": loaded.spec.ledger, "entity": loaded.spec.entity}


def _file_read(files: Iterable[LoadedFile]) -> list[PackFinding]:
    return [
        PackFinding(
            PackCheck.FILE_READ,
            issue.code,
            issue.blocks,
            MESSAGES[issue.code],
            ledger=loaded.spec.ledger,
            entity=loaded.spec.entity,
            row=issue.row,
            column=issue.column,
        )
        for loaded in files
        for issue in loaded.issues
    ]


def _control_totals(files: Iterable[LoadedFile]) -> list[PackFinding]:
    found = []
    for loaded in files:
        if any(issue.code == "file_refused" for issue in loaded.issues):
            continue  # file_read already blocks, and a refused file has no rows to count
        spec, where = loaded.spec, _where(loaded)
        if spec.control_rows is not None and spec.control_rows != loaded.row_count:
            found.append(
                finding(
                    PackCheck.CONTROL_TOTAL,
                    "control_rows_mismatch",
                    amount=Decimal(loaded.row_count - spec.control_rows),
                    **where,
                )
            )
        if spec.control_debits is not None and spec.control_debits != loaded.debit_total:
            with exact_arithmetic():
                difference = loaded.debit_total - spec.control_debits
            found.append(
                finding(
                    PackCheck.CONTROL_TOTAL, "control_debits_mismatch", amount=difference, **where
                )
            )
    return found


def _coverage(loaded: LoadedFile, config: RunConfig, *, plan: bool) -> list[PackFinding]:
    year = financial_year(config)
    seen: set[str] = set()
    found: list[PackFinding] = []
    where = _where(loaded)
    late = False
    between: set[str] = set()
    for row in loaded.rows:
        seen.add(row.period)
        allowed = row.period in year or (row.period == OPENING and not plan)
        if not allowed and row.period not in {item.period for item in found}:
            found.append(
                finding(
                    PackCheck.PERIOD_COVERAGE, "period_outside_year", period=row.period, **where
                )
            )
        skipped = row.period in year and row.period not in config.months
        if skipped and row.period < config.reporting:
            between.add(row.period)
        late = late or (not plan and skipped and row.period > config.reporting)
    found.extend(
        finding(PackCheck.PERIOD_COVERAGE, "missing_month", period=month, **where)
        for month in config.months
        if month not in seen and not loaded.blocks
    )
    found.extend(
        finding(PackCheck.PERIOD_COVERAGE, "between_periods", period=period, **where)
        for period in sorted(between)
    )
    if late:
        found.append(finding(PackCheck.PERIOD_COVERAGE, "after_reporting", blocks=False, **where))
    return found


def _from_validation(item: Finding) -> PackFinding:
    check = (
        PackCheck.ACCOUNTING_IDENTITY
        if item.code in _IDENTITY_CODES
        else PackCheck.MAPPING_COMPLETENESS
    )
    return finding(
        check,
        item.code.value,
        blocks=item.blocks,
        ledger=item.ledger,
        account_code=item.account_code,
        entity=item.entity,
        period=item.period,
        amount=item.amount,
    )


def trial_balance(actuals: Iterable[LoadedFile], config: RunConfig) -> list[TrialBalanceRow]:
    return [
        TrialBalanceRow(row.entity, row.period, row.account_code, row.amount, row.ledger)
        for loaded in actuals
        for row in loaded.rows
        if in_run(row, config)
    ]


def _plan_alignment(
    budget: LoadedFile, lines: Sequence[MappingLine], chart: StandardChart
) -> list[PackFinding]:
    mapped = {(line.ledger, line.account_code): line.line_code for line in lines}
    totals: dict[str, Decimal] = defaultdict(Decimal)
    with exact_arithmetic():
        for row in budget.rows:
            totals[row.account_code] += row.amount
    found = []
    ledger = budget.spec.ledger
    for code, total in totals.items():
        line_code = mapped.get((ledger, code))
        if line_code is None:
            if total != 0:
                found.append(
                    finding(
                        PackCheck.PLAN_ALIGNMENT,
                        "budget_unmapped",
                        ledger=ledger,
                        account_code=code,
                        amount=total,
                    )
                )
        elif line_code in chart.postable_codes and chart.line(line_code).statement is Statement.BS:
            found.append(
                finding(
                    PackCheck.PLAN_ALIGNMENT,
                    "budget_on_balance_sheet",
                    blocks=False,
                    ledger=ledger,
                    account_code=code,
                    amount=total,
                )
            )
    return found


def _pl_amounts(
    loaded: LoadedFile,
    lines: Sequence[MappingLine],
    chart: StandardChart,
    config: RunConfig,
) -> dict[tuple[str, str], dict[str, Decimal]]:
    """Each mapped profit and loss account's amount by month of the run."""
    mapped = {(line.ledger, line.account_code): line.line_code for line in lines}
    found: dict[tuple[str, str], dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    with exact_arithmetic():
        for row in loaded.rows:
            line_code = mapped.get((row.ledger, row.account_code))
            if row.period not in config.months or line_code not in chart.postable_codes:
                continue
            if chart.line(line_code).statement is Statement.PL:
                found[(row.account_code, line_code)][row.period] += row.amount
    return found


def _signs(
    loaded: LoadedFile,
    lines: Sequence[MappingLine],
    chart: StandardChart,
    config: RunConfig,
) -> list[PackFinding]:
    """A file that states revenue or costs with the wrong sign, as many budgets are typed."""
    mapped = {(line.ledger, line.account_code) for line in lines}
    if any((row.ledger, row.account_code) not in mapped and row.amount for row in loaded.rows):
        # Totals of a partly mapped file mislead, and the unmapped accounts already block.
        return []
    revenue = costs = Decimal(0)
    with exact_arithmetic():
        for (_, line_code), months in _pl_amounts(loaded, lines, chart, config).items():
            total = sum(months.values(), Decimal(0))
            line = chart.line(line_code)
            if "PL.REV" in (line_code, *chart.ancestors(line_code)):
                revenue += total
            elif line.natural_sign == 1 and not line.two_way:
                costs += total
    # Negative costs alone can be one account mapped to the wrong line, which only warns.
    if not (revenue > 0 or (revenue < 0 and costs < 0)):
        return []
    return [finding(PackCheck.ACCOUNTING_IDENTITY, "sign_convention", **_where(loaded))]


def _cumulative(
    loaded: LoadedFile,
    lines: Sequence[MappingLine],
    chart: StandardChart,
    config: RunConfig,
) -> list[PackFinding]:
    """Year-to-date balances read as movements would overstate every total.

    Only a guess from the shape of the figures, so it needs four months and five accounts,
    and the run file can overrule it.
    """
    months = config.months[: config.months.index(config.reporting) + 1]
    if loaded.spec.movements or len(months) < 4:
        return []
    tested = growing = 0
    for amounts in _pl_amounts(loaded, lines, chart, config).values():
        series = [amounts.get(month, Decimal(0)) for month in months]
        if all(value > 0 for value in series) or all(value < 0 for value in series):
            tested += 1
            sizes = [abs(value) for value in series]
            growing += all(a < b for a, b in itertools.pairwise(sizes))
    if tested < 5 or growing * 5 < tested * 4:
        return []
    return [finding(PackCheck.ACCOUNTING_IDENTITY, "looks_cumulative", **_where(loaded))]


def _person(name: str) -> str:
    return "".join(name.split()).casefold()


def run_packs(
    config: RunConfig,
    actuals: Sequence[LoadedFile],
    budgets: Sequence[LoadedFile],
    lines: Sequence[MappingLine],
    chart: StandardChart,
    extra: Sequence[PackFinding] = (),
) -> PackReport:
    """Run every check and collect the findings in a fixed order."""
    files = (*actuals, *budgets)
    found = _file_read(files) + _control_totals(files)
    for loaded in actuals:
        found += _coverage(loaded, config, plan=False)
    for loaded in budgets:
        found += _coverage(loaded, config, plan=True)
    rows = trial_balance(actuals, config)
    found += [_from_validation(item) for item in validate_mapping(rows, lines, chart).findings]
    for loaded in budgets:
        found += _plan_alignment(loaded, lines, chart)
    for loaded in files:
        found += _signs(loaded, lines, chart, config)
    for loaded in actuals:
        found += _cumulative(loaded, lines, chart, config)
    found += extra
    if _person(config.prepared_by) == _person(config.approved_by):
        # A waiver of SOD-03 lets the preparer approve their own mapping. The pack
        # says so in a warning and on its cover, instead of being blocked.
        if "SOD-03" in config.self_reviewed:
            found.append(finding(PackCheck.FOUR_EYES, "self_reviewed", blocks=False))
        else:
            found.append(finding(PackCheck.FOUR_EYES, "same_person"))
    return PackReport(tuple(found))
