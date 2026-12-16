"""Actual against budget by line, with materiality (09 FP&A variance)."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_calc.budget import LineVariance, Materiality, budget_variances

D = Decimal
LOOSE = Materiality(amount=D(0), percent=D(0))


def one(actual: str | None, budget: str | None, materiality: Materiality = LOOSE) -> LineVariance:
    actuals = {} if actual is None else {"L": D(actual)}
    budgets = {} if budget is None else {"L": D(budget)}
    (result,) = budget_variances(actuals, budgets, ["L"], materiality)
    return result


def test_variance_is_actual_minus_budget():
    result = one("1200", "1000")
    assert (result.actual, result.budget, result.variance) == (D(1200), D(1000), D(200))


def test_a_missing_figure_counts_as_zero():
    assert one(None, "500").variance == D(-500)
    assert one("500", None).actual == D(500)


def test_percent_is_against_the_size_of_the_budget_to_one_place():
    assert one("1200", "1000").percent == D("20.0")
    assert one("-1150", "-1000").percent == D("-15.0")
    assert one("1", "3").percent == D("-66.7")


def test_percent_rounds_half_to_even():
    assert one("1000.5", "1000").percent == D("0.0")
    assert one("1001.5", "1000").percent == D("0.2")


def test_no_budget_means_no_percent():
    assert one("700", None).percent is None
    assert one("700", "0").percent is None


def test_a_lower_debit_is_favourable_on_every_profit_and_loss_line():
    assert one("-1200", "-1000").favourable is True
    assert one("900", "1000").favourable is True
    assert one("1100", "1000").favourable is False
    assert one("1000", "1000").favourable is None


def test_material_needs_both_the_amount_and_the_percent():
    rule = Materiality(amount=D(100), percent=D(10))
    assert one("1200", "1000", rule).material
    assert not one("1050", "1000", rule).material
    assert not one("10150", "10000", rule).material
    assert not one("1000", "1000", rule).material


def test_the_percent_test_uses_the_exact_ratio_not_the_rounded_one():
    rule = Materiality(amount=D(1), percent=D(5))
    near = one("10496", "10000", rule)
    assert near.percent == D("5.0") and not near.material
    assert one("10500", "10000", rule).material


def test_with_no_budget_only_the_amount_decides():
    rule = Materiality(amount=D(100), percent=D(10))
    assert one("150", None, rule).material
    assert not one("50", None, rule).material


def test_lines_keep_the_order_asked_for():
    result = budget_variances({"B": D(1)}, {"A": D(2)}, ["B", "A", "C"], LOOSE)
    assert [line.line_code for line in result] == ["B", "A", "C"]


@pytest.mark.parametrize(("amount", "percent"), [("-1", "0"), ("0", "-1"), ("NaN", "0")])
def test_a_bad_materiality_is_refused(amount, percent):
    with pytest.raises(ValueError, match="materiality"):
        Materiality(amount=D(amount), percent=D(percent))


amounts = st.decimals(min_value=-(10**9), max_value=10**9, places=2, allow_nan=False)


@given(st.dictionaries(st.sampled_from("ABCDE"), st.tuples(amounts, amounts)))
def test_variances_add_up_to_the_total_difference(figures):
    actual = {line: pair[0] for line, pair in figures.items()}
    budget = {line: pair[1] for line, pair in figures.items()}
    result = budget_variances(actual, budget, sorted(figures), LOOSE)
    assert sum((line.variance for line in result), D(0)) == sum(actual.values(), D(0)) - sum(
        budget.values(), D(0)
    )
