"""Template rules: layer 3 of the mapping cascade (07 section 5).

Two kinds of evidence, both curated data, not learned:
- **Code ranges** from the standard UK SME nominal structure, such as 4000 to 4999 for sales.
  A range names a *family* (a chart line, often a total) and, where it is safe, a default line.
  A range applies only to ASCII-digit codes of the same width as its bounds, so a three-digit
  code or a code Excel has stripped of its leading zero never falls into a four-digit range.
- **Description phrases** per postable line, matched as whole words. A longer phrase hides the
  phrases inside it, so "bank charges" is not also read as "bank". Words are compared in their
  singular form (``singular``), so "gains on sales" matches the phrase "gain on sale" instead of
  falling back to "sales".

Only a range and a description that agree reach the pre-selection band. Either one alone is
a hint the user must pick from, and evidence that conflicts drops lower still. Nothing here
reaches auto-accept: only exact reuse of an approved mapping does that.

The ranges and phrases come from general knowledge of UK SME charts [A]. They need curating
against real exports before their precision can be stated.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from importlib import resources
from types import MappingProxyType
from typing import Final

from cairn_core.mapping.chart import ChartError, StandardChart, load_standard_chart

UK_SME_TEMPLATE_ID: Final = "uk_sme_nominal_v1"
NARROW_RANGE_SIZE: Final = 100
AGREE_NARROW: Final = 0.92
AGREE_WIDE: Final = 0.85
RANGE_ALONE_NARROW: Final = 0.70
RANGE_ALONE_WIDE: Final = 0.60
DESCRIPTION_ALONE: Final = 0.70
GROUP_ALONE: Final = 0.60
AMBIGUOUS: Final = 0.50
DISAGREE: Final = 0.50
_RANGE_COLUMNS: Final = ("low", "high", "family", "default_line")
_PHRASE_COLUMNS: Final = ("line_code", "phrases")
_WORD: Final = re.compile(r"[^\W_]+")
_MIN_PLURAL: Final = 4
_NOT_PLURAL: Final = ("ss", "us", "is", "as")


class TemplateError(ValueError):
    """A template is malformed."""


class MatchReason(StrEnum):
    RANGE_AND_DESCRIPTION_AGREE = "range_and_description_agree"
    RANGE_ONLY = "range_only"
    DESCRIPTION_ONLY = "description_only"
    GROUP_ONLY = "group_only"
    RANGE_DESCRIPTION_DISAGREE = "range_description_disagree"
    AMBIGUOUS_DESCRIPTION = "ambiguous_description"
    NO_MATCH = "no_match"


@dataclass(frozen=True, slots=True)
class CodeRange:
    """A run of nominal codes that belong to one family of lines."""

    low: str
    high: str
    family: str
    default_line: str | None

    @property
    def size(self) -> int:
        return int(self.high) - int(self.low) + 1

    @property
    def narrow(self) -> bool:
        return self.size <= NARROW_RANGE_SIZE

    def contains(self, code: str) -> bool:
        return (
            len(code) == len(self.low)
            and code.isascii()
            and code.isdigit()
            and int(self.low) <= int(code) <= int(self.high)
        )


@dataclass(frozen=True, slots=True)
class TemplateMatch:
    """What the template suggests for one account. Reasons are fixed text."""

    line_code: str | None
    confidence: float
    reason: MatchReason
    alternatives: tuple[str, ...] = ()


def words(text: str) -> tuple[str, ...]:
    """Lower-cased whole words, ignoring punctuation."""
    return tuple(_WORD.findall(text.casefold()))


def singular(word: str) -> str:
    """A plain English singular, the same for a word and its regular plural.

    Only the regular endings: "liabilities" to "liability", "losses" to "loss", "taxes" to
    "tax", "assets" to "asset". Short words and words ending "ss", "us", "is" or "as" ("gas",
    "bonus", "basis") are left alone. It is applied to phrases and names alike, so a rare wrong
    singular ("series" to "sery") still compares equal on both sides.
    """
    if len(word) < _MIN_PLURAL or not word.endswith("s") or word.endswith(_NOT_PLURAL):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes")):
        return word[:-2]
    return word[:-1]


def phrase_words(text: str) -> tuple[str, ...]:
    """The words of a phrase or account name as the template compares them."""
    return tuple(singular(word) for word in words(text))


@dataclass(frozen=True, slots=True)
class Template:
    """Validated template rules. Build one with ``parse_template``."""

    template_id: str
    chart: StandardChart
    ranges: tuple[CodeRange, ...]
    phrases: Mapping[tuple[str, ...], frozenset[str]]

    @property
    def phrase_lines(self) -> frozenset[str]:
        return frozenset(line for lines in self.phrases.values() for line in lines)

    def match(
        self,
        code: str,
        name: str,
        *,
        group: str = "",
        allowed: frozenset[str] | None = None,
    ) -> TemplateMatch:
        """The template's suggestion for an account code and description.

        ``group`` is the ledger's own heading for the account, such as "Depreciation" above
        "Equipment". A heading is broader than a name, so it never overrides one: it is used
        when the name names no line, and to choose among the lines the name names. ``allowed``
        is the set of lines the account's own type permits (``cairn_core.mapping.account_type``):
        no evidence outside it is used, and a code range with no allowed line is ignored.
        """
        candidates, from_group = self._evidence(name, group, allowed)
        containing = [
            rule
            for rule in self.ranges
            if rule.contains(code) and self._family_allowed(rule.family, allowed)
        ]
        if not containing:
            if from_group and len(candidates) == 1:
                return TemplateMatch(next(iter(candidates)), GROUP_ALONE, MatchReason.GROUP_ONLY)
            return _description_only(candidates)
        rule = min(containing, key=lambda item: item.size)
        if allowed is not None and rule.default_line not in allowed:
            rule = CodeRange(rule.low, rule.high, rule.family, None)
        found = self._with_range(rule, candidates)
        if not from_group or found.reason is not MatchReason.RANGE_AND_DESCRIPTION_AGREE:
            return found
        # A heading that agrees with the range is still only a heading: never pre-selected.
        return TemplateMatch(found.line_code, GROUP_ALONE, MatchReason.GROUP_ONLY)

    def _lines(self, text: str, allowed: frozenset[str] | None) -> frozenset[str]:
        lines = self._described_lines(phrase_words(text))
        return lines if allowed is None else lines & allowed

    def _evidence(
        self, name: str, group: str, allowed: frozenset[str] | None
    ) -> tuple[frozenset[str], bool]:
        """The candidate lines, and whether they come from the group heading alone."""
        named = self._lines(name, allowed)
        grouped = self._lines(group, allowed) if group else frozenset()
        if named:
            return (named & grouped) or named, False
        return grouped, bool(grouped)

    def _family_allowed(self, family: str, allowed: frozenset[str] | None) -> bool:
        return allowed is None or any(self._in_family(line, family) for line in allowed)

    def spans(self, tokens: tuple[str, ...]) -> list[tuple[int, int, frozenset[str]]]:
        """Where each template phrase occurs in some words: start, end and the lines named."""
        tokens = tuple(singular(word) for word in tokens)
        return [
            (start, start + len(phrase), lines)
            for phrase, lines in self.phrases.items()
            for start in range(len(tokens) - len(phrase) + 1)
            if tokens[start : start + len(phrase)] == phrase
        ]

    def _described_lines(self, tokens: tuple[str, ...]) -> frozenset[str]:
        spans = self.spans(tokens)
        kept = [
            lines
            for start, end, lines in spans
            if not any(s <= start and end <= e and (s, e) != (start, end) for s, e, _ in spans)
        ]
        return frozenset(line for lines in kept for line in lines)

    def _in_family(self, line: str, family: str) -> bool:
        return line == family or family in self.chart.ancestors(line)

    def _with_range(self, rule: CodeRange, candidates: frozenset[str]) -> TemplateMatch:
        if not candidates:
            alone = RANGE_ALONE_NARROW if rule.narrow else RANGE_ALONE_WIDE
            return TemplateMatch(
                rule.default_line, alone if rule.default_line else 0.0, MatchReason.RANGE_ONLY
            )
        inside = sorted(line for line in candidates if self._in_family(line, rule.family))
        if len(inside) == 1:
            agree = AGREE_NARROW if rule.narrow else AGREE_WIDE
            return TemplateMatch(inside[0], agree, MatchReason.RANGE_AND_DESCRIPTION_AGREE)
        if inside:
            return TemplateMatch(
                rule.default_line, AMBIGUOUS, MatchReason.AMBIGUOUS_DESCRIPTION, tuple(inside)
            )
        return TemplateMatch(
            rule.default_line,
            DISAGREE,
            MatchReason.RANGE_DESCRIPTION_DISAGREE,
            tuple(sorted(candidates)),
        )


def _description_only(candidates: frozenset[str]) -> TemplateMatch:
    if not candidates:
        return TemplateMatch(None, 0.0, MatchReason.NO_MATCH)
    if len(candidates) == 1:
        return TemplateMatch(
            next(iter(candidates)), DESCRIPTION_ALONE, MatchReason.DESCRIPTION_ONLY
        )
    return TemplateMatch(
        None, AMBIGUOUS, MatchReason.AMBIGUOUS_DESCRIPTION, tuple(sorted(candidates))
    )


def _rows(text: str, columns: tuple[str, ...], kind: str) -> list[list[str]]:
    rows = [row for row in csv.reader(io.StringIO(text)) if row]
    if not rows or tuple(rows[0]) != columns:
        raise TemplateError(f"the {kind} file has the wrong header")
    for row in rows[1:]:
        if len(row) != len(columns):
            raise TemplateError(f"a {kind} row has {len(row)} columns, expected {len(columns)}")
    return rows[1:]


def _line(chart: StandardChart, code: str) -> None:
    try:
        chart.line(code)
    except ChartError as error:
        raise TemplateError(str(error)) from None


def _parse_range(chart: StandardChart, row: list[str]) -> CodeRange:
    low, high, family, default = row
    if not (low.isascii() and low.isdigit() and high.isascii() and high.isdigit()):
        raise TemplateError(f"range {low}-{high}: bounds must be ASCII digits")
    if len(low) != len(high):
        raise TemplateError(f"range {low}-{high}: bounds differ in width")
    if int(low) > int(high):
        raise TemplateError(f"range {low}-{high}: low is above high")
    _line(chart, family)
    if default:
        _line(chart, default)
        if not chart.line(default).is_postable:
            raise TemplateError(f"range {low}-{high}: default {default} is not postable")
        if default != family and family not in chart.ancestors(default):
            raise TemplateError(f"range {low}-{high}: default {default} is not under {family}")
    return CodeRange(low, high, family, default or None)


def _check_nesting(ranges: Iterable[CodeRange]) -> None:
    items = list(ranges)
    for index, first in enumerate(items):
        for second in items[index + 1 :]:
            if len(first.low) != len(second.low):
                continue
            a, b = (int(first.low), int(first.high)), (int(second.low), int(second.high))
            if a[1] < b[0] or b[1] < a[0]:
                continue
            nested = (a[0] <= b[0] and b[1] <= a[1]) or (b[0] <= a[0] and a[1] <= b[1])
            if a == b or not nested:
                raise TemplateError(f"ranges {first.low}-{first.high} and {second.low} overlap")


def _parse_phrases(
    chart: StandardChart, rows: list[list[str]]
) -> dict[tuple[str, ...], frozenset[str]]:
    found: dict[tuple[str, ...], set[str]] = {}
    seen: set[str] = set()
    for line_code, cell in rows:
        _line(chart, line_code)
        if not chart.line(line_code).is_postable:
            raise TemplateError(f"phrases for {line_code}: the line is not postable")
        if line_code in seen:
            raise TemplateError(f"duplicate phrase row for {line_code}")
        seen.add(line_code)
        for phrase in cell.split(";"):
            tokens = phrase_words(phrase)
            if not tokens:
                raise TemplateError(f"phrases for {line_code}: an empty phrase")
            found.setdefault(tokens, set()).add(line_code)
    return {phrase: frozenset(lines) for phrase, lines in found.items()}


def parse_template(
    template_id: str, chart: StandardChart, ranges_text: str, phrases_text: str
) -> Template:
    """Read and check template rules against a chart."""
    ranges = tuple(_parse_range(chart, row) for row in _rows(ranges_text, _RANGE_COLUMNS, "range"))
    _check_nesting(ranges)
    phrases = _parse_phrases(chart, _rows(phrases_text, _PHRASE_COLUMNS, "phrase"))
    return Template(template_id, chart, ranges, MappingProxyType(phrases))


def _read_data(name: str) -> str:
    return resources.files(__package__).joinpath("charts", name).read_text(encoding="utf-8")


def load_uk_sme_template(chart: StandardChart | None = None) -> Template:
    """The packaged UK SME template for the Cairn Standard Chart."""
    chart = chart or load_standard_chart()
    if chart is load_standard_chart():
        return _packaged_template()
    return _build_packaged(chart)


@cache
def _packaged_template() -> Template:
    return _build_packaged(load_standard_chart())


def _build_packaged(chart: StandardChart) -> Template:
    return parse_template(
        UK_SME_TEMPLATE_ID,
        chart,
        _read_data(f"{UK_SME_TEMPLATE_ID}_ranges.csv"),
        _read_data(f"{chart.chart_id}_phrases.csv"),
    )
