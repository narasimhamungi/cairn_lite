"""The figures a reviewer checks each sentence of the commentary against.

- A sentence about a line comes with that line, the lines under it that have figures, and
  every account mapped to any of them, with the account's actual and budget for the
  sentence's period: the reporting month, or the year to date.
- The sentence about profit comes with the profit and loss as the pack shows it.
- The sentence that says nothing was material comes with the lines the commentary looks at.

Amounts are shown the way the sentence shows them, through the line's natural sign, so the
accounts add up to the line's figure. A variance is positive when it is better than budget,
as in the pack's tables. Accounts are named by ledger and code only, as everywhere in
results.json; the run's mapping.csv gives their names.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from cairn_calc.budget import LineVariance
from cairn_core.analysis.commentary import COMMENTED_LINES, NOTHING_KEY, PROFIT, Sentence
from cairn_core.analysis.inputs import SourceRow
from cairn_core.mapping.chart import StandardChart, exact_arithmetic
from cairn_core.mapping.validate import MappingLine


@dataclass(frozen=True, slots=True)
class LineFigures:
    line_code: str
    actual: Decimal
    budget: Decimal
    variance: Decimal  # positive is better than budget
    percent: Decimal | None  # the variance as a share of budget, positive when better


@dataclass(frozen=True, slots=True)
class AccountFigures:
    ledger: str
    account_code: str
    line_code: str
    actual: Decimal
    budget: Decimal


@dataclass(frozen=True, slots=True)
class Evidence:
    lines: tuple[LineFigures, ...]
    accounts: tuple[AccountFigures, ...] = ()


@dataclass(frozen=True, slots=True)
class Books:
    """The rows and mapping the statements were built from, adjustments included."""

    actuals: Sequence[SourceRow]
    budget: Sequence[SourceRow]
    lines: Sequence[MappingLine]


def _signed(amount: Decimal, sign: int) -> Decimal:
    """``amount`` through a line's natural sign. A zero stays zero: never ``-0``, which is
    what a zero times -1 gives."""
    signed = amount * sign
    return signed if signed else signed.copy_abs()


def _line(item: LineVariance, chart: StandardChart) -> LineFigures:
    sign = chart.line(item.line_code).natural_sign
    percent = None if item.percent is None else -item.percent
    return LineFigures(
        item.line_code,
        _signed(item.actual, sign),
        _signed(item.budget, sign),
        -item.variance,
        percent,
    )


def _lines(
    codes: Iterable[str], by_line: Mapping[str, LineVariance], chart: StandardChart
) -> tuple[LineFigures, ...]:
    return tuple(_line(by_line[code], chart) for code in codes if code in by_line)


def _accounts(
    key: str, under: frozenset[str], periods: frozenset[str], books: Books, chart: StandardChart
) -> tuple[AccountFigures, ...]:
    """Every account mapped to a line in ``under``, with its actual and budget in ``periods``."""
    mapped = {(m.ledger, m.account_code): m.line_code for m in books.lines if m.line_code in under}
    totals: dict[tuple[str, str], list[Decimal]] = {}
    with exact_arithmetic():
        for column, rows in enumerate((books.actuals, books.budget)):
            for row in rows:
                account = (row.ledger, row.account_code)
                if row.period in periods and account in mapped:
                    totals.setdefault(account, [Decimal(0), Decimal(0)])[column] += row.amount
    sign = chart.line(key).natural_sign
    order = {line.code: at for at, line in enumerate(chart.lines)}
    found = [
        AccountFigures(
            ledger, code, mapped[(ledger, code)], _signed(actual, sign), _signed(budget, sign)
        )
        for (ledger, code), (actual, budget) in totals.items()
        if actual or budget
    ]
    return tuple(sorted(found, key=lambda a: (order[a.line_code], a.ledger, a.account_code)))


def evidence(
    sentence: Sentence,
    variances: Sequence[LineVariance],
    periods: frozenset[str],
    shown: Sequence[str],
    books: Books,
    chart: StandardChart,
) -> Evidence:
    """What ``sentence`` is built from. ``variances`` and ``periods`` are its part of the
    commentary's; ``shown`` lists the profit and loss lines the pack shows."""
    by_line = {item.line_code: item for item in variances}
    if sentence.key == PROFIT:
        return Evidence(_lines(shown, by_line, chart))
    if sentence.key == NOTHING_KEY:
        return Evidence(_lines(COMMENTED_LINES, by_line, chart))
    key = sentence.key
    under = frozenset(
        {key, *(line.code for line in chart.lines if key in chart.ancestors(line.code))}
    )
    children = [
        line.code
        for line in chart.lines
        if line.parent == key
        and line.code in by_line
        and (by_line[line.code].actual or by_line[line.code].budget)
    ]
    return Evidence(
        _lines((key, *children), by_line, chart), _accounts(key, under, periods, books, chart)
    )
