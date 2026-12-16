"""Statements and commentary from mapped rows."""

from decimal import Decimal

from analysis_support import BUDGET_ROWS, TB_ROWS, TRUTH

from cairn_calc.budget import Materiality, budget_variances
from cairn_core.analysis.commentary import COMMENTED_LINES, NOTHING_MATERIAL, commentary, money
from cairn_core.analysis.inputs import SourceRow
from cairn_core.analysis.statements import build_statements
from cairn_core.mapping.chart import Statement, load_standard_chart
from cairn_core.mapping.validate import MappingLine

CHART = load_standard_chart()
PL_CODES = tuple(line.code for line in CHART.lines if line.statement is Statement.PL)
RULE = Materiality(Decimal(400), Decimal(5))
MONTHS = ("2026-01", "2026-02")


def tb_rows():
    return [
        SourceRow("main", "T1", period, code, name, Decimal(debit or 0) - Decimal(credit or 0))
        for period, code, name, debit, credit in TB_ROWS
    ]


def budget_rows():
    return [SourceRow("main", "T1", p, code, name, Decimal(a)) for p, code, name, a in BUDGET_ROWS]


LINES = [MappingLine(code, line, "main") for code, line in TRUTH.items()]


def test_the_fixture_gives_the_expected_statements():
    result = build_statements(tb_rows(), budget_rows(), LINES, CHART, MONTHS, "2026-02")
    assert result.months == MONTHS
    assert result.actual_pl["2026-01"]["PL.PROFIT"] == Decimal(-1500)
    assert result.actual_pl["2026-02"]["PL.PROFIT"] == Decimal(-2000)
    assert result.actual_ytd["PL.REV"] == Decimal(-11000)
    assert result.actual_ytd["PL.PROFIT"] == Decimal(-3500)
    assert result.budget_ytd["PL.PROFIT"] == Decimal(-4000)
    assert result.budget_pl["2026-02"]["PL.COGS"] == Decimal(2000)
    assert result.balance_sheet["BS.CA.BANK"] == Decimal(13500)
    assert result.balance_sheet["BS.EQUITY"] == Decimal(-10000)
    assert result.balance_check == 0
    assert "BS.CA.BANK" not in result.actual_ytd and "PL.REV" not in result.balance_sheet


def test_an_earlier_reporting_month_limits_the_year_and_balance_sheet():
    result = build_statements(tb_rows(), budget_rows(), LINES, CHART, MONTHS, "2026-01")
    assert result.months == ("2026-01",)
    assert result.actual_ytd["PL.PROFIT"] == Decimal(-1500)
    assert result.balance_sheet["BS.CA.BANK"] == Decimal(11500)
    assert result.balance_check == 0


def test_an_unbalanced_input_shows_in_the_balance_check():
    rows = [*tb_rows(), SourceRow("main", "T1", "2026-02", "1200", "Bank", Decimal(7))]
    result = build_statements(rows, budget_rows(), LINES, CHART, MONTHS, "2026-02")
    assert result.balance_check == Decimal(7)


def variances(actual, budget):
    return budget_variances(CHART.rollup(actual), CHART.rollup(budget), PL_CODES, RULE)


def name(code):
    return CHART.line(code).name


def test_the_fixture_commentary_reads_as_expected():
    result = build_statements(tb_rows(), budget_rows(), LINES, CHART, MONTHS, "2026-02")
    found = budget_variances(result.actual_ytd, result.budget_ytd, PL_CODES, RULE)
    assert commentary(found, CHART, "GBP") == (
        "The period shows a profit of £3,500 against a budgeted profit of £4,000, "
        "£500 (12.5%) worse than budget.",
        f"Cost of sales was £4,500 against a budget of £4,000, £500 (12.5%) worse than budget, "
        f"mostly {name('PL.COGS.MATERIALS')} (£500).",
    )


def test_a_loss_is_described_as_a_loss():
    found = variances(
        {"PL.REV.GOODS": Decimal(-1000), "PL.ADMIN.IT": Decimal(3000)},
        {"PL.REV.GOODS": Decimal(-1000), "PL.ADMIN.IT": Decimal(1000)},
    )
    assert commentary(found, CHART, "GBP")[0] == (
        "The period shows a loss of £2,000 against a budgeted profit of £0, "
        "£2,000 worse than budget."
    )


def test_more_revenue_is_better_and_a_cost_overrun_is_worse():
    found = variances(
        {"PL.REV.GOODS": Decimal(-12000), "PL.STAFF.WAGES": Decimal(6000)},
        {"PL.REV.GOODS": Decimal(-10000), "PL.STAFF.WAGES": Decimal(5000)},
    )
    _, revenue, staff = commentary(found, CHART, "GBP")
    assert revenue.startswith(
        "Revenue was £12,000 against a budget of £10,000, £2,000 (20.0%) better"
    )
    assert staff.startswith("Staff costs were £6,000 against a budget of £5,000")
    assert "worse than budget" in staff


def test_at_most_five_lines_in_order_of_size():
    sizes = {
        "PL.REV.GOODS": -900,
        "PL.COGS.MATERIALS": 800,
        "PL.STAFF.WAGES": 1700,
        "PL.PREMISES.RENT": 600,
        "PL.SELLING.MARKETING": 1500,
        "PL.ADMIN.IT": 1000,
        "PL.RND": 3000,
    }
    found = variances({code: Decimal(size) for code, size in sizes.items()}, {})
    lines = commentary(found, CHART, "GBP")[1:]
    assert len(lines) == 5
    assert [line.split(" w")[0] for line in lines] == [
        name(code) for code in ("PL.RND", "PL.STAFF", "PL.SELLING", "PL.ADMIN", "PL.REV")
    ]


def test_the_driver_runs_the_same_way_as_its_line():
    found = variances(
        {"PL.ADMIN.IT": Decimal(2000), "PL.ADMIN.LEGAL": Decimal(0)},
        {"PL.ADMIN.IT": Decimal(1000), "PL.ADMIN.LEGAL": Decimal(1800)},
    )
    # IT is £1,000 worse, legal is £1,800 better, so admin is £800 better because of legal.
    (sentence,) = commentary(found, CHART, "GBP")[1:]
    assert "better than budget" in sentence
    assert sentence.endswith(f"mostly {name('PL.ADMIN.LEGAL')} (£1,800).")


def test_nothing_material_says_so():
    found = variances({"PL.REV.GOODS": Decimal(-1000)}, {"PL.REV.GOODS": Decimal(-1010)})
    assert commentary(found, CHART, "GBP")[1:] == (
        f"{NOTHING_MATERIAL} The largest differences were in Revenue (£10 (1.0%) worse).",
    )


def test_money_rounds_half_to_even_with_separators():
    assert money(Decimal("2.5"), "GBP") == "£2"
    assert money(Decimal("1234567.5"), "USD") == "$1,234,568"
    assert money(Decimal(-40), "INR") == "-INR 40"


def test_money_shows_the_scale_after_the_figure():
    assert money(Decimal("1234.6"), "USD", "thousands") == "$1,235k"
    assert money(Decimal(-40), "GBP", "millions") == "-£40m"
    assert money(Decimal(7), "XXX") == "XXX 7"


def test_commentary_covers_every_group_of_the_profit_and_loss_account():
    structure = {"PL.GROSS", "PL.OPEX", "PL.EBIT", "PL.PBT"}
    groups = {
        line.code
        for line in CHART.lines
        if line.parent in structure | {"PL.PROFIT"} and line.code not in structure
    }
    assert groups == set(COMMENTED_LINES)
