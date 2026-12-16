"""Reviewer decisions, prior mappings and the accounts a run maps.

Every account in the data gets a suggestion. An account the reviewer listed takes the
reviewer's line. An unlisted account keeps its suggestion only when the suggestion needs no
one to look at it on its own (auto-accept or batch-confirm); otherwise it stays unmapped, and
validation blocks the run until a decision is added.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Final, Literal

from cairn_core.analysis.config import OPENING, RunConfig
from cairn_core.analysis.inputs import LoadedFile
from cairn_core.analysis.packs import PackCheck, PackFinding, finding, in_run
from cairn_core.analysis.tables import ReviewError as ReviewError
from cairn_core.analysis.tables import from_spreadsheet_safe, read_rows, require
from cairn_core.mapping.account_type import type_lines
from cairn_core.mapping.chart import StandardChart, exact_arithmetic
from cairn_core.mapping.suggest import (
    ApprovalPolicy,
    Band,
    CompanyRule,
    PriorMapping,
    SourceAccount,
    Suggestion,
    suggest_mappings,
)
from cairn_core.mapping.template import Template
from cairn_core.mapping.validate import MappingLine

_ACCEPTED_BANDS: Final = frozenset({Band.AUTO_ACCEPT, Band.BATCH_CONFIRM})
Source = Literal["reviewer", "accepted", "none"]


@dataclass(frozen=True, slots=True)
class Decision:
    ledger: str
    account_code: str
    line_code: str


@dataclass(frozen=True, slots=True)
class ReviewedAccount:
    ledger: str
    account_code: str
    account_name: str = field(repr=False)
    suggestion: Suggestion
    final_line: str | None
    source: Source


def load_decisions(path: Path) -> tuple[Decision, ...]:
    columns = ("ledger", "account_code", "line_code")
    found = []
    for number, row in read_rows(path, columns):
        require(row, columns, path, number)
        found.append(Decision(row["ledger"], row["account_code"], row["line_code"]))
    return tuple(found)


def load_prior(path: Path) -> dict[str, tuple[PriorMapping, ...]]:
    columns = ("ledger", "account_code", "account_name", "line_code")
    found: dict[str, list[PriorMapping]] = defaultdict(list)
    for number, row in read_rows(path, columns):
        require(row, ("ledger", "account_code", "line_code"), path, number)
        found[from_spreadsheet_safe(row["ledger"])].append(
            PriorMapping(
                from_spreadsheet_safe(row["account_code"]),
                from_spreadsheet_safe(row["account_name"]),
                row["line_code"],
            )
        )
    return {ledger: tuple(items) for ledger, items in found.items()}


def load_rules(path: Path) -> tuple[CompanyRule, ...]:
    columns = ("line_code", "low", "high", "phrase")
    found = []
    for number, row in read_rows(path, columns):
        require(row, ("line_code",), path, number)
        found.append(
            CompanyRule(
                row["line_code"], row["low"] or None, row["high"] or None, row["phrase"] or None
            )
        )
    return tuple(found)


@dataclass(slots=True)
class _Totals:
    name: str = ""
    account_type: str = ""
    account_group: str = ""
    activity: Decimal = Decimal(0)
    closing: Decimal = Decimal(0)


def _accounts(
    actuals: Sequence[LoadedFile], budgets: Sequence[LoadedFile], config: RunConfig
) -> dict[str, dict[str, _Totals]]:
    """Per ledger, each account's in-year activity and closing balance, in first-seen order.

    Budget files add accounts and names but no amounts: the amounts decide materiality,
    so they come from the actuals alone.
    """
    found: dict[str, dict[str, _Totals]] = defaultdict(dict)
    with exact_arithmetic():
        sources = [(loaded, True) for loaded in actuals] + [(loaded, False) for loaded in budgets]
        for loaded, counts in sources:
            for row in loaded.rows:
                totals = found[row.ledger].setdefault(row.account_code, _Totals())
                totals.name = totals.name or row.account_name
                totals.account_type = totals.account_type or row.account_type
                totals.account_group = totals.account_group or row.account_group
                if not counts or not in_run(row, config):
                    continue
                totals.closing += row.amount
                if row.period != OPENING:
                    totals.activity += row.amount
    return found


def _final(suggestion: Suggestion, decision: Decision | None) -> tuple[str | None, Source]:
    if decision is not None:
        return decision.line_code, "reviewer"
    if suggestion.line_code is not None and suggestion.band in _ACCEPTED_BANDS:
        return suggestion.line_code, "accepted"
    return None, "none"


def _decisions(
    config: RunConfig, known: dict[str, dict[str, _Totals]]
) -> tuple[dict[tuple[str, str], Decision], list[PackFinding]]:
    chosen: dict[tuple[str, str], Decision] = {}
    found = []
    for decision in load_decisions(config.decisions):
        key = (decision.ledger, decision.account_code)
        where: dict[str, Any] = {"ledger": decision.ledger, "account_code": decision.account_code}
        if key in chosen:
            found.append(finding(PackCheck.MAPPING_COMPLETENESS, "decision_duplicate", **where))
        elif decision.account_code not in known.get(decision.ledger, {}):
            found.append(
                finding(
                    PackCheck.MAPPING_COMPLETENESS,
                    "decision_unknown_account",
                    blocks=False,
                    **where,
                )
            )
        else:
            chosen[key] = decision
    return chosen, found


def review_accounts(
    actuals: Sequence[LoadedFile],
    config: RunConfig,
    chart: StandardChart,
    template: Template,
    budgets: Sequence[LoadedFile] = (),
) -> tuple[tuple[ReviewedAccount, ...], tuple[PackFinding, ...]]:
    """Suggest a line for every account, then apply the reviewer's decisions."""
    known = _accounts(actuals, budgets, config)
    chosen, found = _decisions(config, known)
    prior = load_prior(config.prior) if config.prior else {}
    rules = load_rules(config.rules) if config.rules else ()
    policy = ApprovalPolicy(material_amount=config.mapping_material)
    reviewed = []
    for ledger, accounts in known.items():
        items = [
            SourceAccount(
                code,
                totals.name,
                totals.activity,
                totals.closing,
                totals.account_type,
                totals.account_group,
            )
            for code, totals in accounts.items()
        ]
        suggestions = suggest_mappings(
            items,
            chart=chart,
            template=template,
            policy=policy,
            prior=prior.get(ledger, ()),
            company_rules=rules,
        )
        for item, suggestion in zip(items, suggestions, strict=True):
            line, source = _final(suggestion, chosen.get((ledger, item.code)))
            reviewed.append(ReviewedAccount(ledger, item.code, item.name, suggestion, line, source))
        found.extend(_type_findings(ledger, items, reviewed, chart))
    return tuple(reviewed), tuple(found)


def _type_findings(
    ledger: str,
    items: Sequence[SourceAccount],
    reviewed: Sequence[ReviewedAccount],
    chart: StandardChart,
) -> list[PackFinding]:
    """Account types Cairn cannot read, and final lines an account's own type rules out."""
    final = {a.account_code: a.final_line for a in reviewed if a.ledger == ledger}
    found = []
    unread = False
    for item in items:
        if not item.account_type:
            continue
        allowed = type_lines(chart, item.account_type)
        line = final.get(item.code)
        if allowed is None:
            unread = True
        elif line is not None and line not in allowed:
            found.append(
                finding(
                    PackCheck.MAPPING_COMPLETENESS,
                    "line_against_type",
                    blocks=False,
                    ledger=ledger,
                    account_code=item.code,
                )
            )
    if unread:
        found.append(
            finding(PackCheck.MAPPING_COMPLETENESS, "type_unread", blocks=False, ledger=ledger)
        )
    return found


def mapping_lines(accounts: Sequence[ReviewedAccount]) -> tuple[MappingLine, ...]:
    return tuple(
        MappingLine(account.account_code, account.final_line, account.ledger)
        for account in accounts
        if account.final_line is not None
    )
