"""The Cairn Standard Chart: its shape, its signs, and how totals are computed."""

from dataclasses import replace
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_core.mapping.chart import (
    ChartError,
    LineType,
    Presentation,
    Statement,
    load_standard_chart,
    parse_chart,
)

CHART = load_standard_chart()
HEADER = "line_code,name,uk_name,statement,line_type,natural_sign,parent,is_total,is_postable\n"
ROOT = "R,Root,,PL,total,-1,,1,0\n"


def parse(*rows: str):
    return parse_chart("test", HEADER + "".join(rows))


def test_the_chart_has_about_120_lines():
    assert 100 <= len(CHART.lines) <= 140


TWO_WAY = {
    "PL.OTHER_OP.DISPOSALS",
    "PL.OTHER_OP.FX",
    "PL.NON_OP",
    "PL.TAX.DEFERRED",
    "BS.CL.SUSPENSE",
}


def test_the_chart_has_an_id_for_mapping_versions_to_record():
    assert CHART.chart_id == "cairn_std_v6"


def test_v4_has_the_same_lines_as_v3_and_only_adds_phrases():
    v3 = load_standard_chart("cairn_std_v3")
    assert CHART.lines == v3.lines


def test_v2_is_v1_plus_net_ppe_and_other_non_operating_items():
    v1 = load_standard_chart("cairn_std_v1")
    v2 = load_standard_chart("cairn_std_v2")
    assert v1.chart_id == "cairn_std_v1"
    assert {line.code for line in v2.lines} - {line.code for line in v1.lines} == {
        "BS.NCA.PPE",
        "PL.NON_OP",
    }
    assert all(v2.line(line.code) == line for line in v1.lines)
    assert v2.ancestors("PL.NON_OP") == ("PL.PBT", "PL.PROFIT")
    assert v2.line("BS.NCA.PPE").name == "Property, plant and equipment, net"


def test_v3_is_v2_with_the_lines_that_run_either_way_marked():
    v2 = load_standard_chart("cairn_std_v2")
    v3 = load_standard_chart("cairn_std_v3")
    assert [line.code for line in v3.lines] == [line.code for line in v2.lines]
    assert {line.code for line in v3.lines if line.two_way} == TWO_WAY
    assert not any(line.two_way for line in v2.lines)
    for line in v2.lines:
        assert v3.line(line.code) == replace(line, two_way=line.code in TWO_WAY)


def test_a_two_way_line_keeps_its_natural_sign_for_presentation():
    assert CHART.line("PL.OTHER_OP.FX").natural_sign == -1
    assert all(CHART.line(code).is_postable for code in TWO_WAY)


TWO_WAY_HEADER = HEADER.replace("is_postable\n", "is_postable,two_way\n")


def test_a_chart_may_add_a_two_way_column():
    chart = parse_chart(
        "test", TWO_WAY_HEADER + "R,Root,,PL,total,-1,,1,0,0\n" + "A,a,,PL,opex,1,R,0,1,1\n"
    )
    assert chart.line("A").two_way
    assert not chart.line("R").two_way


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (("R,Root,,PL,total,-1,,1,0,1\n", "A,a,,PL,opex,1,R,0,1,0\n"), "total cannot be two-way"),
        (("R,Root,,PL,total,-1,,1,0,0\n", "A,a,,PL,opex,1,R,0,1,yes\n"), "two_way"),
        (("R,Root,,PL,total,-1,,1,0,0\n", "A,a,,PL,opex,1,R,0,1\n"), "columns"),
    ],
)
def test_a_bad_two_way_column_is_refused(rows, message):
    with pytest.raises(ChartError, match=message):
        parse_chart("test", TWO_WAY_HEADER + "".join(rows))


def test_an_unknown_packaged_chart_is_refused():
    with pytest.raises(ChartError, match="no packaged chart"):
        load_standard_chart("cairn_std_v9")


def test_only_these_three_lines_have_no_parent():
    roots = {line.code for line in CHART.lines if line.parent is None}
    assert roots == {"PL.PROFIT", "BS.NET_ASSETS", "BS.EQUITY"}


def test_totals_are_never_postable_and_every_other_line_is():
    for line in CHART.lines:
        assert line.is_postable is not line.is_total, line.code


def test_a_child_stays_on_its_parents_statement():
    for line in CHART.lines:
        if line.parent is not None:
            assert CHART.line(line.parent).statement is line.statement, line.code


def test_a_parent_is_always_a_total():
    for line in CHART.lines:
        if line.parent is not None:
            assert CHART.line(line.parent).is_total, line.code


def test_every_total_has_at_least_one_child():
    parents = {line.parent for line in CHART.lines}
    for line in CHART.lines:
        if line.is_total:
            assert line.code in parents, line.code


def test_contra_lines_are_exactly_the_expected_ones():
    assert {line.code for line in CHART.lines if line.is_contra} == {
        "PL.REV.RETURNS",
        "PL.COGS.DISCOUNTS",
        "BS.NCA.INTANGIBLE_AMORT",
        "BS.NCA.ACC_DEPRECIATION",
        "BS.CA.BAD_DEBT_PROVISION",
        "BS.EQUITY.DIVIDENDS",
    }


@pytest.mark.parametrize(
    ("code", "sign"),
    [
        ("PL.REV.GOODS", -1),
        ("PL.COGS.MATERIALS", 1),
        ("PL.PREMISES.RENT", 1),
        ("PL.TAX.CURRENT", 1),
        ("BS.CA.BANK", 1),
        ("BS.CL.PAYABLES", -1),
        ("BS.EQUITY.SHARE_CAPITAL", -1),
        ("BS.NCA.ACC_DEPRECIATION", -1),
        ("PL.REV.RETURNS", 1),
    ],
)
def test_natural_signs_are_debit_positive(code, sign):
    assert CHART.line(code).natural_sign == sign


def test_uk_presentation_uses_the_uk_label_where_one_exists():
    assert CHART.line("PL.REV").label(Presentation.UK) == "Turnover"
    assert CHART.line("PL.REV").label(Presentation.IFRS) == "Revenue"
    assert CHART.line("BS.CL.VAT").label(Presentation.UK) == "VAT"


def test_uk_presentation_falls_back_to_the_standard_name():
    assert CHART.line("PL.PREMISES.RENT").label(Presentation.UK) == "Rent"


def test_a_label_containing_a_comma_is_read_whole():
    assert CHART.line("PL.ADMIN.OFFICE").label(Presentation.UK) == (
        "Printing, postage and stationery"
    )


def test_postable_codes_exclude_totals():
    assert "PL.REV.GOODS" in CHART.postable_codes
    assert "PL.REV" not in CHART.postable_codes


def test_an_unknown_line_is_reported_by_code():
    with pytest.raises(ChartError, match="NOPE"):
        CHART.line("NOPE")


def test_ancestors_run_from_the_parent_to_the_root():
    assert CHART.ancestors("PL.REV.GOODS") == (
        "PL.REV",
        "PL.GROSS",
        "PL.EBIT",
        "PL.PBT",
        "PL.PROFIT",
    )
    assert CHART.ancestors("PL.PROFIT") == ()


def test_statement_and_type_are_typed():
    assert CHART.line("BS.CA.BANK").statement is Statement.BS
    assert CHART.line("BS.CA.BANK").line_type is LineType.ASSET


def test_rollup_fills_every_line_and_adds_up_the_tree():
    totals = CHART.rollup({"PL.REV.GOODS": Decimal("-100"), "PL.PREMISES.RENT": Decimal("30")})
    assert len(totals) == len(CHART.lines)
    assert totals["PL.REV"] == Decimal("-100")
    assert totals["PL.GROSS"] == Decimal("-100")
    assert totals["PL.PREMISES"] == Decimal("30")
    assert totals["PL.OPEX"] == Decimal("30")
    assert totals["PL.PROFIT"] == Decimal("-70")
    assert totals["BS.NET_ASSETS"] == Decimal("0")


def test_rollup_refuses_an_amount_on_a_total():
    with pytest.raises(ChartError, match=r"PL\.REV"):
        CHART.rollup({"PL.REV": Decimal("1")})


def test_rollup_refuses_an_unknown_line():
    with pytest.raises(ChartError, match="NOPE"):
        CHART.rollup({"NOPE": Decimal("1")})


@given(
    st.lists(
        st.tuples(
            st.sampled_from(sorted(CHART.postable_codes)),
            st.decimals(min_value=-(10**9), max_value=10**9, places=2),
        ),
        max_size=30,
    )
)
def test_the_three_roots_always_add_up_to_everything_posted(postings):
    amounts: dict[str, Decimal] = {}
    for code, amount in postings:
        amounts[code] = amounts.get(code, Decimal(0)) + amount
    totals = CHART.rollup(amounts)
    roots = totals["PL.PROFIT"] + totals["BS.NET_ASSETS"] + totals["BS.EQUITY"]
    assert roots == sum(amounts.values(), Decimal(0))


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ((ROOT, "A,a,,PL,opex,1,R,0,1\n", "A,b,,PL,opex,1,R,0,1\n"), "duplicate"),
        ((ROOT, "A,a,,PL,opex,1,MISSING,0,1\n"), "parent"),
        ((ROOT, "A,a,,PL,total,1,R,1,1\n"), "postable"),
        ((ROOT, "A,a,,PL,opex,1,R,0,0\n"), "postable"),
        ((ROOT, "A,a,,PL,opex,2,R,0,1\n"), "natural_sign"),
        ((ROOT, "A,a,,XX,opex,1,R,0,1\n"), "statement"),
        ((ROOT, "A,a,,PL,nonsense,1,R,0,1\n"), "line_type"),
        ((ROOT, "A,a,,PL,opex,1,R,maybe,1\n"), "is_total"),
        ((ROOT, "A,a,extra,cells,PL,opex,1,R,0,1\n"), "columns"),
        ((ROOT, "A,a,,BS,asset,1,R,0,1\n"), "statement"),
        ((ROOT, "B,b,,PL,opex,1,A,0,1\n", "A,a,,PL,opex,1,R,0,1\n"), "total"),
        ((ROOT, ",a,,PL,opex,1,R,0,1\n"), "line_code"),
        (("A,a,,PL,total,1,B,1,0\n", "B,b,,PL,total,1,A,1,0\n"), "cycle"),
        ((ROOT,), "no children"),
    ],
)
def test_a_malformed_chart_is_refused(rows, message):
    with pytest.raises(ChartError, match=message):
        parse(*rows)


def test_a_chart_with_the_wrong_header_is_refused():
    with pytest.raises(ChartError, match="header"):
        parse_chart("test", "code,name\nA,a\n")


def test_a_chart_with_no_lines_is_refused():
    with pytest.raises(ChartError, match="no lines"):
        parse_chart("test", HEADER)


def test_rollup_adds_exactly_or_refuses():
    big = {"PL.REV.GOODS": Decimal("1E+30"), "PL.REV.SERVICES": Decimal(1)}
    assert CHART.rollup(big)["PL.REV"] == Decimal("1000000000000000000000000000001")
    with pytest.raises(ChartError, match="digits"):
        CHART.rollup({"PL.REV.GOODS": Decimal("1E+200"), "PL.REV.SERVICES": Decimal(1)})
