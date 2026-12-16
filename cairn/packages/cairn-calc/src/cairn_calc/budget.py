"""Actual against budget by line, with materiality (09 FP&A variance).

Amounts are debit-positive, so on every profit and loss line a lower debit is better
for profit: a variance below zero is favourable, whether the line is revenue or a cost. The
variance's effect on profit is its negative.

A line is material when its variance reaches the amount threshold and, if it has a budget to
compare against, the percentage threshold too. With no budget there is no percentage, so the
amount alone decides.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from typing import Final

_ZERO: Final = Decimal(0)
_ONE_PLACE: Final = Decimal("0.1")
_DIVISION_DIGITS: Final = 50


@dataclass(frozen=True, slots=True)
class Materiality:
    """The thresholds a variance must reach to be worth explaining."""

    amount: Decimal
    percent: Decimal

    def __post_init__(self) -> None:
        for value in (self.amount, self.percent):
            if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
                raise ValueError("materiality thresholds must be finite Decimals of zero or more")


@dataclass(frozen=True, slots=True)
class LineVariance:
    line_code: str
    actual: Decimal
    budget: Decimal
    variance: Decimal
    percent: Decimal | None
    favourable: bool | None
    material: bool


def _percent(variance: Decimal, budget: Decimal) -> Decimal | None:
    if budget == 0:
        return None
    with localcontext(prec=_DIVISION_DIGITS):
        ratio = variance / abs(budget) * 100
    return ratio.quantize(_ONE_PLACE, rounding=ROUND_HALF_EVEN)


def _line(line_code: str, actual: Decimal, budget: Decimal, rule: Materiality) -> LineVariance:
    variance = actual - budget
    percent = _percent(variance, budget)
    # The percentage test uses the exact ratio, not the rounded figure shown, so that
    # 4.96% does not pass a 5% threshold.
    material = (
        variance != 0
        and abs(variance) >= rule.amount
        and (budget == 0 or abs(variance) * 100 >= rule.percent * abs(budget))
    )
    return LineVariance(
        line_code=line_code,
        actual=actual,
        budget=budget,
        variance=variance,
        percent=percent,
        favourable=None if variance == 0 else variance < 0,
        material=material,
    )


def budget_variances(
    actual: Mapping[str, Decimal],
    budget: Mapping[str, Decimal],
    lines: Sequence[str],
    materiality: Materiality,
) -> tuple[LineVariance, ...]:
    """Each line's variance in the order given. A line with no figure counts as zero."""
    return tuple(
        _line(code, actual.get(code, _ZERO), budget.get(code, _ZERO), materiality) for code in lines
    )
