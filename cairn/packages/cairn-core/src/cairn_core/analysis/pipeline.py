"""One run: from a dataset folder to an approved or blocked result.

The pipeline is stateless and in memory. It reads the run file and inputs, suggests and
reviews the mapping, runs the validation packs and, only when nothing blocks, builds the
statements, variances and commentary. ``results_document`` turns the result into plain data
for ``results.json``: Decimals become strings, and no account name is included.

A sentence a reviewer reworded replaces the template's sentence about the same line, and each
sentence comes with the figures it is built from, for the review gate.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path
from types import MappingProxyType

from cairn_calc.budget import LineVariance, budget_variances
from cairn_core.analysis.adjustments import (
    Adjustment,
    adjustment_findings,
    adjustment_postings,
    load_adjustments,
    load_management,
    management_findings,
)
from cairn_core.analysis.commentary import Sentence, narrative
from cairn_core.analysis.config import ADJUSTMENT_LEDGER, NarrativeEdit, RunConfig, load_config
from cairn_core.analysis.controls import control_findings
from cairn_core.analysis.evidence import Books, Evidence, evidence
from cairn_core.analysis.inputs import LoadedFile, load_file
from cairn_core.analysis.packs import PackCheck, PackFinding, PackReport, finding, run_packs
from cairn_core.analysis.previous import previous_findings
from cairn_core.analysis.review import ReviewedAccount, mapping_lines, review_accounts
from cairn_core.analysis.statements import Statements, build_statements
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic, load_standard_chart
from cairn_core.mapping.template import Template, load_uk_sme_template
from cairn_core.mapping.validate import MappingLine


@cache
def standard_chart() -> StandardChart:
    return load_standard_chart()


@cache
def standard_template() -> Template:
    return load_uk_sme_template(standard_chart())


@dataclass(frozen=True, slots=True)
class RunResult:
    config: RunConfig
    files: tuple[LoadedFile, ...]
    accounts: tuple[ReviewedAccount, ...]
    packs: PackReport
    statements: Statements | None
    month_variances: tuple[LineVariance, ...] = ()
    ytd_variances: tuple[LineVariance, ...] = ()
    month_narrative: tuple[Sentence, ...] = ()
    ytd_narrative: tuple[Sentence, ...] = ()
    adjustments: tuple[Adjustment, ...] = ()
    # What each sentence is built from, by part of the commentary and sentence key.
    evidence: Mapping[tuple[str, str], Evidence] = field(
        default_factory=lambda: MappingProxyType({})
    )

    @property
    def approved(self) -> bool:
        return not self.packs.blocks

    @property
    def month_commentary(self) -> tuple[str, ...]:
        return tuple(sentence.text for sentence in self.month_narrative)

    @property
    def ytd_commentary(self) -> tuple[str, ...]:
        return tuple(sentence.text for sentence in self.ytd_narrative)

    def adjustment_effect(self) -> dict[str, Decimal]:
        """Each adjusted line's total adjustment within the run, debit positive."""
        months = () if self.statements is None else self.statements.months
        effect: dict[str, Decimal] = {}
        with exact_arithmetic():
            for item in self.adjustments:
                if item.period in months:
                    effect[item.line_code] = effect.get(item.line_code, Decimal(0)) + item.amount
        return dict(sorted(effect.items()))


def pl_codes(chart: StandardChart) -> tuple[str, ...]:
    return tuple(line.code for line in chart.lines if line.statement is Statement.PL)


def _current(accounts: Sequence[ReviewedAccount]) -> dict[tuple[str, str], str | None]:
    return {(item.ledger, item.account_code): item.final_line for item in accounts}


def _books(
    actuals: Sequence[LoadedFile],
    budgets: Sequence[LoadedFile],
    lines: Sequence[MappingLine],
    adjustments: Sequence[Adjustment],
) -> Books:
    """Everything the statements are built from: the ledgers and the adjustments."""
    rows, adjusted = adjustment_postings(adjustments, ADJUSTMENT_LEDGER)
    return Books(
        (*(row for loaded in actuals for row in loaded.rows), *rows),
        tuple(row for loaded in budgets for row in loaded.rows),
        (*lines, *adjusted),
    )


def run_folder(folder: Path) -> RunResult:
    """Run one dataset folder. Raises ``ConfigError`` or ``ReviewError`` for unusable setup."""
    config = load_config(folder)
    chart, template = standard_chart(), standard_template()
    actuals = tuple(load_file(spec) for spec in config.actuals)
    budgets = tuple(load_file(spec) for spec in config.budgets)
    accounts, extra = review_accounts(actuals, config, chart, template, budgets)
    lines = mapping_lines(accounts)
    adjustments = () if config.adjustments is None else load_adjustments(config.adjustments)
    checks = [
        *extra,
        *control_findings(config, actuals, budgets, lines, chart),
        *adjustment_findings(adjustments, config, chart),
    ]
    packs = run_packs(config, actuals, budgets, lines, chart, checks)
    files = (*actuals, *budgets)
    books = _books(actuals, budgets, lines, adjustments)
    current = _current(accounts)
    if packs.blocks:
        changed = previous_findings(config, files, current, None, books.actuals, books.lines, chart)
        report = PackReport((*packs.findings, *changed))
        return RunResult(config, files, accounts, report, None, adjustments=adjustments)
    statements = build_statements(
        books.actuals, books.budget, books.lines, chart, config.months, config.reporting
    )
    if statements.balance_check != 0:
        check: PackFinding = finding(
            PackCheck.ACCOUNTING_IDENTITY, "balance_check", amount=statements.balance_check
        )
        report = PackReport((*packs.findings, check))
        return RunResult(config, files, accounts, report, None, adjustments=adjustments)
    figures = () if config.management is None else load_management(config.management)
    agreed = management_findings(figures, statements, config, chart)
    moved = _moved(statements)
    changed = previous_findings(
        config, files, current, statements, books.actuals, books.lines, chart
    )
    packs = PackReport((*packs.findings, *moved, *agreed, *changed))
    if packs.blocks:
        return RunResult(config, files, accounts, packs, None, adjustments=adjustments)
    return _analysed(config, files, accounts, packs, statements, chart, adjustments, books)


def _moved(statements: Statements) -> list[PackFinding]:
    """A note for each account the balance sheet shows on the opposite side."""
    return [
        finding(
            PackCheck.ACCOUNTING_IDENTITY,
            "reclassified",
            blocks=False,
            ledger=item.ledger,
            account_code=item.account_code,
            line_code=item.shown_as,
            amount=item.amount,
        )
        for item in statements.reclassified
    ]


def _analysed(
    config: RunConfig,
    files: tuple[LoadedFile, ...],
    accounts: tuple[ReviewedAccount, ...],
    packs: PackReport,
    statements: Statements,
    chart: StandardChart,
    adjustments: tuple[Adjustment, ...],
    books: Books,
) -> RunResult:
    codes = pl_codes(chart)
    month = config.reporting
    month_variances = budget_variances(
        statements.actual_pl[month], statements.budget_pl[month], codes, config.variance
    )
    ytd_variances = budget_variances(
        statements.actual_ytd, statements.budget_ytd, codes, config.variance
    )
    parts = {
        "year_to_date": (ytd_variances, frozenset(statements.months)),
        "reporting_month": (month_variances, frozenset({month})),
    }
    edits = {(edit.section, edit.line): edit for edit in config.narrative}
    told = {
        section: _edited(
            section, narrative(variances, chart, config.currency, config.amounts_in), edits
        )
        for section, (variances, _) in parts.items()
    }
    shown = shown_pl_codes(statements, chart)
    found = {
        (section, sentence.key): evidence(sentence, *parts[section], shown, books, chart)
        for section, sentences in told.items()
        for sentence in sentences
    }
    unused = [
        finding(PackCheck.NARRATIVE, "edit_unused", blocks=False, line_code=line)
        for (section, line) in edits
        if (section, line) not in found
    ]
    return RunResult(
        config,
        files,
        accounts,
        PackReport((*packs.findings, *unused)),
        statements,
        month_variances,
        ytd_variances,
        month_narrative=told["reporting_month"],
        ytd_narrative=told["year_to_date"],
        adjustments=adjustments,
        evidence=MappingProxyType(found),
    )


def _edited(
    section: str, sentences: Sequence[Sentence], edits: Mapping[tuple[str, str], NarrativeEdit]
) -> tuple[Sentence, ...]:
    """Each sentence a reviewer reworded, in the reviewer's words."""
    return tuple(
        Sentence(item.key, edits[section, item.key].text, edits[section, item.key].edited_by)
        if (section, item.key) in edits
        else item
        for item in sentences
    )


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _finding(item: PackFinding) -> dict[str, object]:
    return {
        "check": item.check.value,
        "code": item.code,
        "blocks": item.blocks,
        "message": item.message,
        "ledger": item.ledger,
        "account_code": item.account_code,
        "entity": item.entity,
        "period": item.period,
        "amount": _text(item.amount),
        "row": item.row,
        "column": item.column,
        "line_code": item.line_code,
    }


def _account(item: ReviewedAccount) -> dict[str, object]:
    suggestion = item.suggestion
    return {
        "ledger": item.ledger,
        "account_code": item.account_code,
        "suggested_line": suggestion.line_code,
        "layer": None if suggestion.layer is None else suggestion.layer.name.lower(),
        "confidence": f"{suggestion.confidence:.2f}",
        "reason": suggestion.reason.value,
        "band": suggestion.band.value,
        "material": suggestion.is_material,
        "preselected": suggestion.preselected,
        "final_line": item.final_line,
        "source": item.source,
    }


def _file(config: RunConfig, loaded: LoadedFile) -> dict[str, object]:
    return {
        "file": config.relative(loaded.spec.file),
        "ledger": loaded.spec.ledger,
        "entity": loaded.spec.entity,
        "kind": loaded.kind.value,
        "layout": loaded.layout.value,
        "rows_in_file": loaded.row_count,
        "amounts_read": len(loaded.rows),
        "debit_total": str(loaded.debit_total),
        "issues": len(loaded.issues),
        "layout_fingerprint": loaded.layout_fingerprint,
        "locked": loaded.spec.locked_sha256 is not None,
    }


def _adjustment(item: Adjustment, chart: StandardChart, months: Sequence[str]) -> dict[str, object]:
    """An adjustment without its reason or evidence, which may name people or documents.

    The line and period are kept only when they are a chart line and a month of the run, so
    text typed into the wrong column is left out too.
    """
    return {
        "row": item.row,
        "line_code": item.line_code if item.line_code in chart.postable_codes else None,
        "period": item.period if item.period in months else None,
        "amount": str(item.amount),
        "prepared_by": item.prepared_by,
        "approved_by": item.approved_by,
    }


def shown_codes(result: RunResult, chart: StandardChart) -> tuple[str, ...]:
    """P&L lines worth showing: every total, and any postable line with a figure."""
    return () if result.statements is None else shown_pl_codes(result.statements, chart)


def shown_pl_codes(statements: Statements, chart: StandardChart) -> tuple[str, ...]:
    """The P&L lines ``shown_codes`` gives, from the statements."""
    used = {
        code
        for figures in (statements.actual_ytd, statements.budget_ytd)
        for code, amount in figures.items()
        if amount != 0
    }
    return tuple(code for code in pl_codes(chart) if chart.line(code).is_total or code in used)


def _variances(items: Sequence[LineVariance], codes: Sequence[str]) -> dict[str, object]:
    by_line = {item.line_code: item for item in items}
    return {
        code: {
            "actual": str(by_line[code].actual),
            "budget": str(by_line[code].budget),
            "variance": str(by_line[code].variance),
            "percent": _text(by_line[code].percent),
            "favourable": by_line[code].favourable,
            "material": by_line[code].material,
        }
        for code in codes
    }


def _figures(figures: Mapping[str, Decimal], codes: Sequence[str] | None = None) -> dict[str, str]:
    keep = figures.keys() if codes is None else codes
    return {code: str(figures[code]) for code in keep if codes is not None or figures[code] != 0}


def _active(figures: Mapping[str, Decimal], codes: Sequence[str]) -> tuple[str, ...]:
    """The shown lines plus any line with a figure in this month.

    A line can net to nil for the year yet move within it. Keeping every line that moved
    lets the next run treat a missing line as nil when it checks for restatements.
    """
    shown = set(codes)
    return tuple(code for code, amount in figures.items() if code in shown or amount != 0)


def _statements(result: RunResult, chart: StandardChart) -> dict[str, object] | None:
    statements = result.statements
    if statements is None:
        return None
    codes = shown_codes(result, chart)
    return {
        "months": list(statements.months),
        "actual_by_month": {
            m: _figures(statements.actual_pl[m], _active(statements.actual_pl[m], codes))
            for m in statements.months
        },
        "budget_by_month": {m: _figures(statements.budget_pl[m], codes) for m in statements.months},
        "reporting_month": _variances(result.month_variances, codes),
        "year_to_date": _variances(result.ytd_variances, codes),
        "balance_sheet": _figures(statements.balance_sheet),
        "balance_check": str(statements.balance_check),
    }


def _sentence(sentence: Sentence, found: Evidence) -> dict[str, object]:
    return {
        "key": sentence.key,
        "text": sentence.text,
        "edited_by": sentence.edited_by,
        "lines": [
            {
                "line_code": line.line_code,
                "actual": str(line.actual),
                "budget": str(line.budget),
                "variance": str(line.variance),
                "percent": _text(line.percent),
            }
            for line in found.lines
        ],
        "accounts": [
            {
                "ledger": account.ledger,
                "account_code": account.account_code,
                "line_code": account.line_code,
                "actual": str(account.actual),
                "budget": str(account.budget),
            }
            for account in found.accounts
        ],
    }


def _narrative(result: RunResult) -> dict[str, object]:
    """Each sentence with its key, its reviser, if any, and the figures it is built from. The
    figures are signed as the sentence shows them, and a variance is positive when better."""
    parts = {"year_to_date": result.ytd_narrative, "reporting_month": result.month_narrative}
    return {
        section: [_sentence(item, result.evidence[section, item.key]) for item in sentences]
        for section, sentences in parts.items()
    }


def _self_review(config: RunConfig) -> dict[str, object]:
    """The waivers a run was done under. Left out when there are none."""
    if not config.self_reviewed:
        return {}
    return {
        "self_reviewed": list(config.self_reviewed),
        "waivers": [
            {
                "rule": note.rule,
                "reason": note.reason,
                "recorded_by": note.recorded_by,
                "recorded_on": note.recorded_on,
                "acknowledged_by": note.acknowledged_by,
            }
            for note in config.waivers
        ],
    }


def results_document(result: RunResult) -> dict[str, object]:
    """The run as plain data: strings, numbers, booleans, lists and dictionaries only."""
    config, chart = result.config, standard_chart()
    return {
        **_self_review(config),
        "company": config.company,
        "currency": config.currency,
        "amounts_in": config.amounts_in,
        "months": list(config.months),
        "every": config.step,
        "reporting": config.reporting,
        "version": config.version,
        "approved": result.approved,
        "prepared_by": config.prepared_by,
        "approved_by": config.approved_by,
        "approval": config.approval,
        "materiality": {
            "variance_amount": str(config.variance.amount),
            "variance_percent": str(config.variance.percent),
            "mapping_amount": str(config.mapping_material),
        },
        "files": [_file(config, loaded) for loaded in result.files],
        "mapping": {
            "accounts": [_account(item) for item in result.accounts],
            "bands": dict(
                sorted(Counter(a.suggestion.band.value for a in result.accounts).items())
            ),
            "sources": dict(sorted(Counter(a.source for a in result.accounts).items())),
        },
        "findings": [_finding(item) for item in result.packs.findings],
        "adjustments": {
            "items": [_adjustment(item, chart, config.months) for item in result.adjustments],
            "effect": {code: str(amount) for code, amount in result.adjustment_effect().items()},
        },
        "statements": _statements(result, chart),
        "commentary": {
            "reporting_month": list(result.month_commentary),
            "year_to_date": list(result.ytd_commentary),
        },
        "narrative": _narrative(result),
    }
