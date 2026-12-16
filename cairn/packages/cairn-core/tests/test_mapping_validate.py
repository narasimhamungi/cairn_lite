"""Blocking mapping validation and the before-and-after impact (07 section 5)."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.suggest import MappingError
from cairn_core.mapping.validate import (
    UNMAPPED_LINE,
    FindingCode,
    ManagementFigure,
    MappingLine,
    TrialBalanceRow,
    impact_diff,
    validate_mapping,
)

CHART = load_standard_chart()
D = Decimal


def row(code: str, amount: str, period: str = "P01", entity: str = "E1") -> TrialBalanceRow:
    return TrialBalanceRow(entity=entity, period=period, account_code=code, amount=D(amount))


TB = [row("4000", "-1000"), row("7100", "300"), row("1200", "700")]
LINES = [
    MappingLine("4000", "PL.REV.GOODS"),
    MappingLine("7100", "PL.PREMISES.RENT"),
    MappingLine("1200", "BS.CA.BANK"),
]


def codes(result) -> set[FindingCode]:
    return {finding.code for finding in result.findings}


def test_a_complete_balanced_mapping_passes():
    result = validate_mapping(TB, LINES, CHART)
    assert not result.blocks
    assert result.findings == ()


def test_an_unmapped_account_with_activity_blocks():
    result = validate_mapping(TB, LINES[:2], CHART)
    assert result.blocks
    (finding,) = result.findings
    assert finding.code is FindingCode.UNMAPPED_ACTIVITY
    assert finding.account_code == "1200"


def test_an_unmapped_account_with_no_activity_does_not_block():
    result = validate_mapping([*TB, row("9999", "0")], LINES, CHART)
    assert not result.blocks


def test_activity_in_any_one_period_counts_even_if_it_nets_to_zero():
    rows = [
        *TB,
        row("9999", "5", "P01"),
        row("9999", "-5", "P02"),
        row("1200", "-5", "P01"),
        row("1200", "5", "P02"),
    ]
    result = validate_mapping(rows, LINES, CHART)
    assert FindingCode.UNMAPPED_ACTIVITY in codes(result)


def test_an_account_mapped_twice_blocks():
    lines = [*LINES, MappingLine("7100", "PL.PREMISES.RATES")]
    result = validate_mapping(TB, lines, CHART)
    assert result.blocks
    assert FindingCode.DOUBLE_MAPPED in codes(result)


def test_the_same_mapping_repeated_still_blocks():
    result = validate_mapping(TB, [*LINES, LINES[0]], CHART)
    assert FindingCode.DOUBLE_MAPPED in codes(result)


def test_a_mapping_to_a_total_blocks():
    lines = [MappingLine("4000", "PL.REV"), *LINES[1:]]
    result = validate_mapping(TB, lines, CHART)
    assert result.blocks
    assert FindingCode.NOT_POSTABLE in codes(result)


def test_a_mapping_to_an_unknown_line_blocks():
    lines = [MappingLine("4000", "NOPE"), *LINES[1:]]
    result = validate_mapping(TB, lines, CHART)
    assert result.blocks
    assert FindingCode.UNKNOWN_LINE in codes(result)


def test_a_trial_balance_that_does_not_balance_blocks_per_entity_and_period():
    rows = [*TB, row("4000", "-10", "P02"), row("1200", "10", "P02", entity="E2")]
    result = validate_mapping(rows, LINES, CHART)
    unbalanced = [f for f in result.findings if f.code is FindingCode.TB_UNBALANCED]
    assert {(f.entity, f.period, f.amount) for f in unbalanced} == {
        ("E1", "P02", D("-10")),
        ("E2", "P02", D("10")),
    }
    assert result.blocks


def test_a_debit_heavy_revenue_line_is_flagged_but_does_not_block():
    rows = [row("4000", "200"), row("1200", "-200")]
    result = validate_mapping(rows, LINES, CHART)
    signs = [f for f in result.findings if f.code is FindingCode.NATURAL_SIGN]
    assert {f.account_code for f in signs} == {"4000", "1200"}
    assert not result.blocks


def test_a_contra_line_running_its_natural_way_is_not_flagged():
    rows = [row("0051", "-50"), row("8000", "50")]
    lines = [
        MappingLine("0051", "BS.NCA.ACC_DEPRECIATION"),
        MappingLine("8000", "PL.DA.DEPRECIATION"),
    ]
    assert validate_mapping(rows, lines, CHART).findings == ()


def test_mapped_totals_that_match_the_management_pl_pass():
    figures = [
        ManagementFigure("P01", "PL.REV", D("-1000")),
        ManagementFigure("P01", "PL.PROFIT", D("-700")),
    ]
    assert not validate_mapping(TB, LINES, CHART, management=figures).blocks


def test_a_management_pl_difference_beyond_tolerance_blocks():
    figures = [ManagementFigure("P01", "PL.PROFIT", D("-690"))]
    strict = validate_mapping(TB, LINES, CHART, management=figures)
    loose = validate_mapping(TB, LINES, CHART, management=figures, tolerance=D("10"))
    (finding,) = strict.findings
    assert finding.code is FindingCode.MANAGEMENT_PL_MISMATCH
    assert finding.amount == D("-10")
    assert strict.blocks
    assert not loose.blocks


def test_a_management_figure_for_a_period_with_no_rows_compares_against_zero():
    figures = [ManagementFigure("P09", "PL.REV", D("-5"))]
    assert validate_mapping(TB, LINES, CHART, management=figures).blocks


def test_a_management_figure_for_an_unknown_line_is_refused():
    with pytest.raises(MappingError, match="NOPE"):
        validate_mapping(TB, LINES, CHART, management=[ManagementFigure("P01", "NOPE", D(1))])


def test_a_negative_tolerance_is_refused():
    with pytest.raises(MappingError):
        validate_mapping(TB, LINES, CHART, tolerance=D("-1"))


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity"])
def test_a_non_finite_amount_is_refused(amount):
    with pytest.raises(MappingError):
        row("4000", amount)


def test_findings_hold_no_account_names():
    result = validate_mapping(TB, LINES[:2], CHART)
    assert set(result.findings[0].__dataclass_fields__) == {
        "code",
        "blocks",
        "ledger",
        "account_code",
        "line_code",
        "entity",
        "period",
        "amount",
    }


def test_impact_shows_every_line_and_the_unmapped_bucket():
    before = [MappingLine("4000", "PL.REV.GOODS"), MappingLine("7100", "PL.PREMISES.RENT")]
    after = [
        MappingLine("4000", "PL.REV.SERVICES"),
        MappingLine("7100", "PL.PREMISES.RENT"),
        MappingLine("1200", "BS.CA.BANK"),
    ]
    impact = {item.line_code: item for item in impact_diff(TB, before, after, CHART)}
    assert len(impact) == len(CHART.lines) + 1
    assert impact["PL.REV.GOODS"].before == D("-1000")
    assert impact["PL.REV.GOODS"].after == D(0)
    assert impact["PL.REV.SERVICES"].change == D("-1000")
    assert impact["PL.REV"].change == D(0)
    assert impact[UNMAPPED_LINE].before == D("700")
    assert impact[UNMAPPED_LINE].after == D(0)
    assert impact["BS.CA.BANK"].change == D("700")


def test_impact_lists_lines_in_chart_order_then_unmapped():
    impact = impact_diff(TB, LINES, LINES, CHART)
    assert [item.line_code for item in impact] == [
        *(line.code for line in CHART.lines),
        UNMAPPED_LINE,
    ]


def test_impact_refuses_an_account_mapped_twice():
    with pytest.raises(MappingError, match="7100"):
        impact_diff(TB, [*LINES, MappingLine("7100", "PL.PREMISES.RATES")], LINES, CHART)


def test_impact_refuses_a_mapping_to_a_total():
    with pytest.raises(MappingError, match=r"PL\.REV"):
        impact_diff(TB, LINES, [MappingLine("4000", "PL.REV")], CHART)


ACCOUNTS = st.sampled_from(["4000", "7100", "1200", "2100", "9999"])
LINE_CODES = st.sampled_from(sorted(CHART.postable_codes))


def mapping_strategy():
    return st.dictionaries(ACCOUNTS, LINE_CODES).map(
        lambda found: [MappingLine(code, line) for code, line in found.items()]
    )


@given(
    st.lists(st.tuples(ACCOUNTS, st.decimals(-(10**9), 10**9, places=2)), max_size=20),
    mapping_strategy(),
    mapping_strategy(),
)
def test_impact_conserves_the_total_on_both_sides(postings, before, after):
    rows = [row(code, str(amount)) for code, amount in postings]
    total = sum((item.amount for item in rows), D(0))
    impact = {item.line_code: item for item in impact_diff(rows, before, after, CHART)}
    for side in ("before", "after"):
        roots = sum(
            (
                getattr(impact[code], side)
                for code in ("PL.PROFIT", "BS.NET_ASSETS", "BS.EQUITY", UNMAPPED_LINE)
            ),
            D(0),
        )
        assert roots == total


def test_nothing_to_check_blocks():
    assert {f.code for f in validate_mapping([], LINES, CHART).findings} == {FindingCode.NO_ROWS}
    assert FindingCode.NO_LINES in codes(validate_mapping(TB, [], CHART))


def test_a_duplicated_row_blocks_even_though_it_still_balances():
    result = validate_mapping(TB * 2, LINES, CHART)
    assert result.blocks
    assert FindingCode.DUPLICATE_ROW in codes(result)


def test_a_management_figure_can_be_for_one_entity():
    rows = [*TB, row("4000", "-50", entity="E2"), row("1200", "50", entity="E2")]
    figure = ManagementFigure("P01", "PL.REV", D("-1000"), entity="E1")
    assert not validate_mapping(rows, LINES, CHART, management=[figure]).blocks


def test_the_same_code_in_two_ledgers_is_two_accounts():
    rows = [
        TrialBalanceRow("E1", "P01", "4000", D("-10"), ledger="a"),
        TrialBalanceRow("E1", "P01", "4000", D("10"), ledger="b"),
    ]
    lines = [
        MappingLine("4000", "PL.REV.GOODS", ledger="a"),
        MappingLine("4000", "PL.COGS.MATERIALS", ledger="b"),
    ]
    assert validate_mapping(rows, lines, CHART).findings == ()
    unmapped = validate_mapping(rows, lines[:1], CHART)
    (finding,) = [f for f in unmapped.findings if f.code is FindingCode.UNMAPPED_ACTIVITY]
    assert (finding.ledger, finding.account_code) == ("b", "4000")


def test_huge_and_tiny_amounts_are_added_exactly():
    rows = [row("4000", "1E+30"), row("7100", "1"), row("1200", "-1E+30")]
    result = validate_mapping(rows, LINES, CHART)
    unbalanced = [f for f in result.findings if f.code is FindingCode.TB_UNBALANCED]
    assert [f.amount for f in unbalanced] == [D(1)]


def test_a_two_way_line_is_never_flagged_for_its_sign():
    rows = [row("7900", "50"), row("2100", "-50")]
    lines = [MappingLine("7900", "PL.OTHER_OP.FX"), MappingLine("2100", "BS.CL.PAYABLES")]
    assert validate_mapping(rows, lines, CHART).findings == ()
    v2 = load_standard_chart("cairn_std_v2")
    flagged = validate_mapping(rows, lines, v2).findings
    assert [(f.code, f.account_code) for f in flagged] == [(FindingCode.NATURAL_SIGN, "7900")]
