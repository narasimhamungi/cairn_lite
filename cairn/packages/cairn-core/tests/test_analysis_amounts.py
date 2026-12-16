"""Amount and month text as finance exports write it."""

from decimal import Decimal

import pytest

from cairn_core.analysis.amounts import AmountError, parse_amount, parse_month

D = Decimal


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1234", D("1234")),
        ("-12.5", D("-12.5")),
        ("1,234.50", D("1234.50")),
        ("(250.00)", D("-250.00")),
        ("£1,000", D("1000")),
        ("-£75.10", D("-75.10")),
        ("  42  ", D("42")),
        (D("3.10"), D("3.10")),
        (7, D(7)),
        (0.1, D("0.1")),
        (1234567.0, D("1234567.0")),
    ],
)
def test_amounts_people_write_are_read_exactly(value, expected):
    assert parse_amount(value) == expected


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_empty_cell_has_no_amount(value):
    assert parse_amount(value) is None


@pytest.mark.parametrize(
    "value",
    [True, "1.2.3", "n/a", "1,23", "12,34.5", "--5", "(-5)", "£-5", "5-", D("NaN"), float("inf")],
)
def test_text_that_is_not_an_amount_is_refused(value):
    with pytest.raises(AmountError):
        parse_amount(value)


@pytest.mark.parametrize(
    "name", ["2026-01", "Jan-26", "Jan 26", "Jan 2026", "January 2026", "01/2026", " jan-2026 "]
)
def test_month_headings_become_year_and_month(name):
    assert parse_month(name) == "2026-01"


@pytest.mark.parametrize("name", ["Total", "2026-13", "Q1", "Jan", "13/2026", "Janu 2026", ""])
def test_headings_that_are_not_months_are_not_guessed(name):
    assert parse_month(name) is None


def test_september_has_its_usual_spellings():
    assert {parse_month(name) for name in ("Sep-26", "Sept 2026", "September 2026")} == {"2026-09"}
