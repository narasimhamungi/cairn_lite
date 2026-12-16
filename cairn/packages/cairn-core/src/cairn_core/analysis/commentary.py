"""Template commentary on budget variances.

The wording is fixed, so the same figures always give the same sentences, and it names only
Standard Chart lines, never source accounts. Amounts are shown the way a reader
expects: revenue and profit as positive figures, through each line's natural sign, in whole
currency units, or in thousands or millions when the run file says so ("$1,235k").

Each sentence has a key, the line it is about, so that a reviewer's edit of it finds the same
sentence in the next version of the pack.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Final

from cairn_calc.budget import LineVariance
from cairn_core.analysis.config import AMOUNT_SCALES
from cairn_core.mapping.chart import StandardChart

PROFIT: Final = "PL.PROFIT"
MAX_LINES: Final = 5
COMMENTED_LINES: Final = (
    "PL.REV",
    "PL.COGS",
    "PL.STAFF",
    "PL.PREMISES",
    "PL.SELLING",
    "PL.ADMIN",
    "PL.RND",
    "PL.DA",
    "PL.OTHER_OP",
    "PL.NON_OP",
    "PL.FINANCE",
    "PL.TAX",
)
NOTHING_MATERIAL: Final = (
    "No individual line moved from budget by more than the materiality threshold."
)
# The key of the sentence that says nothing was material.
NOTHING_KEY: Final = "none"
SENTENCE_KEYS: Final = frozenset({PROFIT, *COMMENTED_LINES, NOTHING_KEY})
_PLURAL_ENDINGS: Final = ("costs", "expenses")
_SYMBOLS: Final = {"GBP": "£", "USD": "$", "EUR": "€"}


def money(amount: Decimal, currency: str, scale: str = "units") -> str:
    """A whole amount with separators, such as ``£1,235``, ``-£40`` or ``$1,235k``."""
    whole = amount.quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    sign = "-" if whole < 0 else ""
    return f"{sign}{symbol}{abs(whole):,}{AMOUNT_SCALES[scale]}"


@dataclass(frozen=True, slots=True)
class _Units:
    currency: str
    scale: str

    def show(self, amount: Decimal) -> str:
        return money(amount, self.currency, self.scale)


def _shown(amount: Decimal, chart: StandardChart, code: str) -> Decimal:
    return amount * chart.line(code).natural_sign


def _verb(label: str) -> str:
    return "were" if label.endswith(_PLURAL_ENDINGS) else "was"


def _direction(item: LineVariance) -> str:
    return "better" if item.favourable else "worse"


def _by(item: LineVariance, units: _Units) -> str:
    size = units.show(abs(item.variance))
    return f"{size} ({abs(item.percent)}%)" if item.percent is not None else size


def _result(amount: Decimal, units: _Units) -> str:
    kind = "profit" if amount >= 0 else "loss"
    return f"{kind} of {units.show(abs(amount))}"


def _profit_sentence(item: LineVariance, chart: StandardChart, units: _Units) -> str:
    actual = _result(_shown(item.actual, chart, PROFIT), units)
    budget = _result(_shown(item.budget, chart, PROFIT), units)
    if item.variance == 0:
        return f"The period shows a {actual}, in line with a budgeted {budget}."
    return (
        f"The period shows a {actual} against a budgeted {budget}, "
        f"{_by(item, units)} {_direction(item)} than budget."
    )


def _driver(
    item: LineVariance, by_line: Mapping[str, LineVariance], chart: StandardChart
) -> LineVariance | None:
    children = [
        by_line[line.code]
        for line in chart.lines
        if line.parent == item.line_code and line.code in by_line
    ]
    same_way = [child for child in children if child.variance * item.variance > 0]
    return max(same_way, key=lambda child: abs(child.variance), default=None)


def _line_sentence(
    item: LineVariance, by_line: Mapping[str, LineVariance], chart: StandardChart, units: _Units
) -> str:
    line = chart.line(item.line_code)
    actual = units.show(_shown(item.actual, chart, line.code))
    budget = units.show(_shown(item.budget, chart, line.code))
    text = (
        f"{line.name} {_verb(line.name)} {actual} against a budget of {budget}, "
        f"{_by(item, units)} {_direction(item)} than budget"
    )
    driver = _driver(item, by_line, chart)
    if driver is not None:
        name = chart.line(driver.line_code).name
        text += f", mostly {name} ({units.show(abs(driver.variance))})"
    return text + "."


@dataclass(frozen=True, slots=True)
class Sentence:
    """One sentence of commentary, and the line it is about: a Standard Chart code, or
    ``NOTHING_KEY``. ``edited_by`` names the reviewer whose wording replaced the template's."""

    key: str
    text: str
    edited_by: str | None = None


def _nothing_material(
    by_line: Mapping[str, LineVariance], chart: StandardChart, units: _Units
) -> str:
    """No line crossed both thresholds, so name the largest differences all the same."""
    largest = sorted(
        (by_line[code] for code in COMMENTED_LINES if code in by_line and by_line[code].variance),
        key=lambda item: -abs(item.variance),
    )[:3]
    if not largest:
        return NOTHING_MATERIAL
    parts = [
        f"{chart.line(item.line_code).name} ({_by(item, units)} {_direction(item)})"
        for item in largest
    ]
    return f"{NOTHING_MATERIAL} The largest differences were in {', '.join(parts)}."


def narrative(
    variances: Sequence[LineVariance],
    chart: StandardChart,
    currency: str,
    scale: str = "units",
) -> tuple[Sentence, ...]:
    """The profit sentence, then up to five material lines by size of variance."""
    units = _Units(currency, scale)
    by_line = {item.line_code: item for item in variances}
    sentences = []
    if PROFIT in by_line:
        sentences.append(Sentence(PROFIT, _profit_sentence(by_line[PROFIT], chart, units)))
    order = {code: at for at, code in enumerate(COMMENTED_LINES)}
    material = sorted(
        (by_line[code] for code in COMMENTED_LINES if code in by_line and by_line[code].material),
        key=lambda item: (-abs(item.variance), order[item.line_code]),
    )
    if not material:
        return (*sentences, Sentence(NOTHING_KEY, _nothing_material(by_line, chart, units)))
    sentences.extend(
        Sentence(item.line_code, _line_sentence(item, by_line, chart, units))
        for item in material[:MAX_LINES]
    )
    return tuple(sentences)


def commentary(
    variances: Sequence[LineVariance],
    chart: StandardChart,
    currency: str,
    scale: str = "units",
) -> tuple[str, ...]:
    """The sentences of ``narrative``, as text."""
    return tuple(sentence.text for sentence in narrative(variances, chart, currency, scale))
