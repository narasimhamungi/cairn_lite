"""The mapping suggestion cascade and its confidence bands (07 section 5).

Layers, in order, and the first that speaks wins:
1. **Exact reuse.** The same code, verbatim, and the same description (ignoring case and
   spacing) were mapped in the company's approved version. Confidence 1.0.
2. **Company rules.** The company's own code ranges and description phrases. Rules that point
   at different lines leave the choice to the user. A phrase rule whose words sit inside a
   longer template phrase for another line ("rent" in "rent received") is not pre-selected.
   A range-only rule is the company's own decision and is not second-guessed.
3. **Template rules.** The UK SME template (``cairn_core.mapping.template``).

Layers 4 (learned similarity) and 5 (AI) are not in R1-lite.

A rule or template suggestion is not pre-selected when the account's balance runs against
the line's natural sign (a credit on a debtors line, a debit on accumulated depreciation), or
when it disagrees with the line the account had before.

When the source gives an account type, template evidence outside the lines that type allows is
not used, and a company rule that points outside them is not pre-selected. An
account group joins the template's description evidence. Exact reuse is not second-guessed:
the run's review flags a reused line the type does not allow.

Bands decide what a person must do. Only exact reuse can auto-accept, whatever the policy says,
and only for an immaterial account. Below the pre-selection threshold the user picks. Above
it, a material account needs explicit confirmation. An account is material when its activity
or its closing balance reaches the threshold.

Suggestions hold codes, line codes and fixed reasons only, never an account description,
so they are safe to log.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Final

from cairn_core.mapping.account_type import type_lines
from cairn_core.mapping.chart import ChartError, StandardChart
from cairn_core.mapping.template import CodeRange, MatchReason, Template, words

EXACT_REUSE_CONFIDENCE: Final = 1.0
COMPANY_RULE_CONFIDENCE: Final = 0.95
CONFLICT_CONFIDENCE: Final = 0.50
DISAGREES_WITH_HISTORY: Final = 0.75
AGAINST_NATURAL_SIGN: Final = 0.75
AGAINST_ACCOUNT_TYPE: Final = 0.75
CONTRADICTED_BY_TEMPLATE: Final = 0.75
_ZERO: Final = Decimal(0)


class MappingError(ValueError):
    """Mapping input is inconsistent: a bad rule, policy, account or prior mapping."""


class Layer(IntEnum):
    EXACT_REUSE = 1
    COMPANY_RULE = 2
    TEMPLATE = 3


class Band(StrEnum):
    AUTO_ACCEPT = "auto_accept"
    BATCH_CONFIRM = "batch_confirm"
    EXPLICIT_CONFIRM = "explicit_confirm"
    USER_PICKS = "user_picks"
    UNMAPPED = "unmapped"


class SuggestReason(StrEnum):
    EXACT_REUSE = "exact_reuse"
    COMPANY_RULE = "company_rule"
    COMPANY_RULES_CONFLICT = "company_rules_conflict"
    NO_SUGGESTION = "no_suggestion"


@dataclass(frozen=True, slots=True)
class ApprovalPolicy:
    """Thresholds for the bands. ``material_amount`` has no default on purpose."""

    material_amount: Decimal
    auto_accept: float = 0.98
    preselect: float = 0.80

    def __post_init__(self) -> None:
        if not self.material_amount.is_finite() or self.material_amount < 0:
            raise MappingError("material_amount must be a finite amount of zero or more")
        if not 0 < self.preselect < self.auto_accept <= 1:
            raise MappingError("thresholds must satisfy 0 < preselect < auto_accept <= 1")


@dataclass(frozen=True, slots=True)
class SourceAccount:
    """An account from the source, with its activity in scope and closing balance.

    Both are debit-positive. The closing balance matters for balance sheet accounts, whose
    movement in a period can be small while what they hold is large.
    """

    code: str
    name: str = field(repr=False)
    activity: Decimal
    closing_balance: Decimal = _ZERO
    account_type: str = field(default="", repr=False)
    account_group: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if not self.code:
            raise MappingError("an account has no code")
        for amount in (self.activity, self.closing_balance):
            if not isinstance(amount, Decimal) or not amount.is_finite():
                raise MappingError(f"account {self.code}: amounts must be finite Decimals")

    @property
    def balance_sign(self) -> int:
        """Which way the account runs: its activity, or its closing balance if it has none."""
        amount = self.activity or self.closing_balance
        return (amount > 0) - (amount < 0)


@dataclass(frozen=True, slots=True)
class PriorMapping:
    """A mapping from the company's approved version."""

    code: str
    name: str = field(repr=False)
    line_code: str


@dataclass(frozen=True, slots=True)
class CompanyRule:
    """A company's own rule: a code range, a description phrase, or both (both must match).

    Phrases are whole words, not regular expressions, so a rule cannot be made slow.
    """

    line_code: str
    low: str | None = None
    high: str | None = None
    phrase: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Suggestion:
    """The cascade's answer for one account."""

    account_code: str
    line_code: str | None
    layer: Layer | None
    confidence: float
    reason: SuggestReason | MatchReason
    band: Band
    is_material: bool
    preselected: bool
    alternatives: tuple[str, ...] = ()
    previous_line: str | None = None


@dataclass(frozen=True, slots=True)
class _Candidate:
    line_code: str | None
    layer: Layer | None
    confidence: float
    reason: SuggestReason | MatchReason
    alternatives: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Rule:
    line_code: str
    code_range: CodeRange | None
    phrase: tuple[str, ...] | None

    def phrase_spans(self, tokens: tuple[str, ...]) -> list[tuple[int, int]]:
        if self.phrase is None:
            return []
        size = len(self.phrase)
        return [
            (start, start + size)
            for start in range(len(tokens) - size + 1)
            if tokens[start : start + size] == self.phrase
        ]

    def matches(self, code: str, tokens: tuple[str, ...]) -> bool:
        if self.code_range is not None and not self.code_range.contains(code):
            return False
        return self.phrase is None or bool(self.phrase_spans(tokens))


def _normalised(name: str) -> str:
    return " ".join(name.casefold().split())


def _check_rule(rule: CompanyRule, chart: StandardChart) -> _Rule:
    try:
        line = chart.line(rule.line_code)
    except ChartError as error:
        raise MappingError(str(error)) from None
    if not line.is_postable:
        raise MappingError(f"a company rule targets {rule.line_code}, which is a total")
    if rule.low is None and rule.high is None and rule.phrase is None:
        raise MappingError(f"a company rule for {rule.line_code} has no range and no phrase")
    code_range = None
    if rule.low is not None or rule.high is not None:
        low, high = rule.low or "", rule.high or ""
        digits = low.isascii() and low.isdigit() and high.isascii() and high.isdigit()
        if not digits or len(low) != len(high) or int(low) > int(high):
            raise MappingError(f"a company rule for {rule.line_code} has a bad code range")
        code_range = CodeRange(low, high, rule.line_code, None)
    phrase = None
    if rule.phrase is not None:
        phrase = words(rule.phrase)
        if not phrase:
            raise MappingError(f"a company rule for {rule.line_code} has an empty phrase")
    return _Rule(rule.line_code, code_range, phrase)


def _unique_by_code[T: (SourceAccount, PriorMapping)](
    items: Iterable[T], kind: str
) -> dict[str, T]:
    found: dict[str, T] = {}
    for item in items:
        if item.code in found:
            raise MappingError(f"duplicate {kind} for account {item.code}")
        found[item.code] = item
    return found


def _from_rules(code: str, tokens: tuple[str, ...], rules: Sequence[_Rule]) -> _Candidate | None:
    lines = sorted({rule.line_code for rule in rules if rule.matches(code, tokens)})
    if not lines:
        return None
    if len(lines) == 1:
        return _Candidate(
            lines[0], Layer.COMPANY_RULE, COMPANY_RULE_CONFIDENCE, SuggestReason.COMPANY_RULE
        )
    return _Candidate(
        None,
        Layer.COMPANY_RULE,
        CONFLICT_CONFIDENCE,
        SuggestReason.COMPANY_RULES_CONFLICT,
        tuple(lines),
    )


def _from_template(
    item: SourceAccount, template: Template, allowed: frozenset[str] | None
) -> _Candidate:
    match = template.match(item.code, item.name, group=item.account_group, allowed=allowed)
    if match.line_code is None and not match.alternatives:
        return _Candidate(None, None, 0.0, SuggestReason.NO_SUGGESTION)
    return _Candidate(
        match.line_code, Layer.TEMPLATE, match.confidence, match.reason, match.alternatives
    )


def _capped(candidate: _Candidate, cap: float, extra: tuple[str, ...] = ()) -> _Candidate:
    return _Candidate(
        candidate.line_code,
        candidate.layer,
        min(candidate.confidence, cap),
        candidate.reason,
        tuple(dict.fromkeys((*candidate.alternatives, *extra))),
    )


def _covering_lines(
    line: str, code: str, tokens: tuple[str, ...], rules: Sequence[_Rule], template: Template
) -> set[str]:
    """Lines a longer template phrase names over the words a phrase rule for ``line`` matched."""
    matched = [
        span
        for rule in rules
        if rule.line_code == line and rule.matches(code, tokens)
        for span in rule.phrase_spans(tokens)
    ]
    return {
        other
        for start, end, lines in template.spans(tokens)
        if line not in lines
        and any(start <= s and e <= end and (start, end) != (s, e) for s, e in matched)
        for other in lines
    }


def _against_template(
    candidate: _Candidate,
    item: SourceAccount,
    rules: Sequence[_Rule],
    template: Template,
) -> _Candidate:
    if candidate.line_code is None:
        return candidate
    covering = _covering_lines(candidate.line_code, item.code, words(item.name), rules, template)
    if not covering:
        return candidate
    return _capped(candidate, CONTRADICTED_BY_TEMPLATE, tuple(sorted(covering)))


def _against_sign(candidate: _Candidate, item: SourceAccount, chart: StandardChart) -> _Candidate:
    sign = item.balance_sign
    if candidate.line_code is None or sign == 0:
        return candidate
    line = chart.line(candidate.line_code)
    if line.two_way or sign == line.natural_sign:
        return candidate
    return _capped(candidate, AGAINST_NATURAL_SIGN)


def _against_type(candidate: _Candidate, allowed: frozenset[str] | None) -> _Candidate:
    if candidate.line_code is None or allowed is None or candidate.line_code in allowed:
        return candidate
    return _capped(candidate, AGAINST_ACCOUNT_TYPE)


def _against_history(candidate: _Candidate, previous: str, chart: StandardChart) -> _Candidate:
    if candidate.line_code == previous:
        return candidate
    offered = (previous,) if previous in chart.postable_codes else ()
    return _capped(candidate, DISAGREES_WITH_HISTORY, offered)


def _band(candidate: _Candidate, is_material: bool, policy: ApprovalPolicy) -> Band:
    if candidate.line_code is None:
        return Band.USER_PICKS if candidate.alternatives else Band.UNMAPPED
    if candidate.confidence < policy.preselect:
        return Band.USER_PICKS
    if is_material:
        return Band.EXPLICIT_CONFIRM
    if candidate.layer is Layer.EXACT_REUSE and candidate.confidence >= policy.auto_accept:
        return Band.AUTO_ACCEPT
    return Band.BATCH_CONFIRM


def _suggest_one(
    item: SourceAccount,
    prior: PriorMapping | None,
    rules: Sequence[_Rule],
    chart: StandardChart,
    template: Template,
    allowed: frozenset[str] | None,
) -> tuple[_Candidate, str | None]:
    if prior is not None:
        reusable = prior.line_code in chart.postable_codes
        if reusable and _normalised(prior.name) == _normalised(item.name):
            candidate = _Candidate(
                prior.line_code,
                Layer.EXACT_REUSE,
                EXACT_REUSE_CONFIDENCE,
                SuggestReason.EXACT_REUSE,
            )
            return candidate, None
    from_rules = _from_rules(item.code, words(item.name), rules)
    if from_rules is not None:
        candidate = _against_type(_against_template(from_rules, item, rules, template), allowed)
    else:
        candidate = _from_template(item, template, allowed)
    candidate = _against_sign(candidate, item, chart)
    if prior is None:
        return candidate, None
    return _against_history(candidate, prior.line_code, chart), prior.line_code


def suggest_mappings(
    accounts: Iterable[SourceAccount],
    *,
    chart: StandardChart,
    template: Template,
    policy: ApprovalPolicy,
    prior: Iterable[PriorMapping] = (),
    company_rules: Iterable[CompanyRule] = (),
) -> tuple[Suggestion, ...]:
    """Suggest a Standard Chart line for each account, in input order."""
    if template.chart is not chart:
        raise MappingError("the template was built for a different chart")
    items = _unique_by_code(accounts, "account")
    priors = _unique_by_code(prior, "prior mapping")
    rules = [_check_rule(rule, chart) for rule in company_rules]
    results = []
    for item in items.values():
        allowed = type_lines(chart, item.account_type) if item.account_type else None
        candidate, previous = _suggest_one(
            item, priors.get(item.code), rules, chart, template, allowed
        )
        size = max(abs(item.activity), abs(item.closing_balance))
        is_material = size >= policy.material_amount
        results.append(
            Suggestion(
                account_code=item.code,
                line_code=candidate.line_code,
                layer=candidate.layer,
                confidence=candidate.confidence,
                reason=candidate.reason,
                band=_band(candidate, is_material, policy),
                is_material=is_material,
                preselected=candidate.line_code is not None
                and candidate.confidence >= policy.preselect,
                alternatives=candidate.alternatives,
                previous_line=previous,
            )
        )
    return tuple(results)
