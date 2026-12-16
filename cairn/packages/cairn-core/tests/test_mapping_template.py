"""Template rules (07 section 5, layer 3): UK SME nominal ranges and description phrases."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.template import (
    MatchReason,
    TemplateError,
    load_uk_sme_template,
    parse_template,
    singular,
)

CHART = load_standard_chart()
TEMPLATE = load_uk_sme_template(CHART)
PRESELECT = 0.80
RANGE_HEADER = "low,high,family,default_line\n"
PHRASE_HEADER = "line_code,phrases\n"


def build(ranges: str = "", phrases: str = ""):
    return parse_template("test", CHART, RANGE_HEADER + ranges, PHRASE_HEADER + phrases)


@pytest.mark.parametrize(
    ("code", "name", "line"),
    [
        ("4000", "Sales", "PL.REV.GOODS"),
        ("7100", "Rent", "PL.PREMISES.RENT"),
        ("1200", "Bank current account", "BS.CA.BANK"),
        ("1100", "Debtors control account", "BS.CA.RECEIVABLES"),
        ("2100", "Creditors control account", "BS.CL.PAYABLES"),
        ("2202", "VAT liability", "BS.CL.VAT"),
        ("8000", "Depreciation", "PL.DA.DEPRECIATION"),
        ("0050", "Motor vehicles", "BS.NCA.VEHICLES"),
        ("3200", "Profit and loss account", "BS.EQUITY.RETAINED"),
        ("9999", "Mispostings", "BS.CL.SUSPENSE"),
    ],
)
def test_a_code_range_and_a_description_that_agree_are_preselected(code, name, line):
    match = TEMPLATE.match(code, name)
    assert match.line_code == line
    assert match.reason is MatchReason.RANGE_AND_DESCRIPTION_AGREE
    assert PRESELECT <= match.confidence < 0.98


def test_a_narrow_range_is_surer_than_a_wide_one():
    narrow = TEMPLATE.match("1200", "Bank current account")
    wide = TEMPLATE.match("4000", "Sales")
    assert narrow.confidence > wide.confidence


def test_a_description_alone_is_only_a_hint():
    match = TEMPLATE.match("200", "Rent")
    assert match.line_code == "PL.PREMISES.RENT"
    assert match.reason is MatchReason.DESCRIPTION_ONLY
    assert match.confidence < PRESELECT


def test_a_code_alone_is_only_a_hint():
    match = TEMPLATE.match("4010", "")
    assert match.reason is MatchReason.RANGE_ONLY
    assert match.line_code == "PL.REV.OTHER"
    assert match.confidence < PRESELECT


def test_a_range_without_a_default_gives_no_line_on_its_own():
    match = TEMPLATE.match("0050", "Asset 7")
    assert match.line_code is None
    assert match.reason is MatchReason.RANGE_ONLY


def test_a_description_from_another_family_drops_below_preselect():
    match = TEMPLATE.match("1240", "Company credit card")
    assert match.reason is MatchReason.RANGE_DESCRIPTION_DISAGREE
    assert match.confidence < PRESELECT
    assert "BS.CL.OTHER" in match.alternatives


def test_depreciation_on_a_fixed_asset_code_is_not_read_as_the_asset():
    match = TEMPLATE.match("0051", "Motor vehicles depreciation")
    assert match.line_code != "BS.NCA.VEHICLES"
    assert match.confidence < PRESELECT
    assert set(match.alternatives) == {"BS.NCA.VEHICLES", "BS.NCA.ACC_DEPRECIATION"}


def test_accumulated_depreciation_is_read_as_the_contra_line():
    match = TEMPLATE.match("0051", "Accumulated depreciation")
    assert match.line_code == "BS.NCA.ACC_DEPRECIATION"
    assert match.confidence >= PRESELECT


def test_a_longer_phrase_outranks_the_words_inside_it():
    assert TEMPLATE.match("7900", "Bank charges").line_code == "PL.ADMIN.BANK"
    assert TEMPLATE.match("2200", "Sales tax control").line_code == "BS.CL.VAT"


def test_two_lines_named_in_one_description_are_ambiguous():
    match = TEMPLATE.match("7100", "Rent and rates")
    assert match.reason is MatchReason.AMBIGUOUS_DESCRIPTION
    assert match.confidence < PRESELECT
    assert set(match.alternatives) == {"PL.PREMISES.RENT", "PL.PREMISES.RATES"}


def test_an_ambiguous_description_without_a_code_gives_no_line():
    match = TEMPLATE.match("ABC", "Rent and rates")
    assert match.line_code is None
    assert match.reason is MatchReason.AMBIGUOUS_DESCRIPTION


def test_words_match_whole_not_inside_other_words():
    assert TEMPLATE.match("X1", "Parental leave").reason is MatchReason.NO_MATCH
    assert TEMPLATE.match("X1", "Currents").reason is MatchReason.NO_MATCH


def test_matching_ignores_case_and_punctuation():
    assert TEMPLATE.match("X1", "RENT - head office").line_code == "PL.PREMISES.RENT"


@pytest.mark.parametrize("code", ["100", "04000", "4000.0", "٤٠٠٠", "4000 ", "-4000", "4 000"])
def test_a_range_applies_only_to_ascii_digits_of_the_same_width(code):
    assert TEMPLATE.match(code, "").reason is MatchReason.NO_MATCH


def test_nothing_matches_an_empty_description_outside_any_range():
    match = TEMPLATE.match("ZZ", "")
    assert match.line_code is None
    assert match.confidence == 0.0


def test_every_template_target_is_postable_or_a_family():
    for rule in TEMPLATE.ranges:
        if rule.default_line is not None:
            assert CHART.line(rule.default_line).is_postable
    for line in TEMPLATE.phrase_lines:
        assert CHART.line(line).is_postable


@given(st.text(max_size=8), st.text(max_size=40))
def test_the_template_never_reaches_auto_accept(code, name):
    match = TEMPLATE.match(code, name)
    assert 0.0 <= match.confidence < 0.98
    if match.confidence >= PRESELECT:
        assert match.reason is MatchReason.RANGE_AND_DESCRIPTION_AGREE
        assert match.line_code is not None


@pytest.mark.parametrize(
    ("ranges", "phrases", "message"),
    [
        ("4000,3999,PL.REV,\n", "", "low"),
        ("4000,49999,PL.REV,\n", "", "width"),
        ("40a0,4999,PL.REV,\n", "", "digits"),
        ("4000,4999,NOPE,\n", "", "NOPE"),
        ("4000,4999,PL.REV,BS.CA.BANK\n", "", "under"),
        ("4000,4999,PL.REV,PL.REV\n", "", "postable"),
        ("4000,4999,PL.REV,\n4500,5500,PL.COGS,\n", "", "overlap"),
        ("4000,4999,PL.REV,\n4000,4999,PL.REV,\n", "", "overlap"),
        ("4000,4999\n", "", "columns"),
        ("", "PL.REV,sales\n", "postable"),
        ("", "PL.REV.GOODS,;\n", "phrase"),
        ("", "PL.REV.GOODS,sales\nPL.REV.GOODS,goods\n", "duplicate"),
    ],
)
def test_a_malformed_template_is_refused(ranges, phrases, message):
    with pytest.raises(TemplateError, match=message):
        build(ranges, phrases)


def test_a_template_with_the_wrong_header_is_refused():
    with pytest.raises(TemplateError, match="header"):
        parse_template("test", CHART, "a,b\n", PHRASE_HEADER)


def test_nested_ranges_are_allowed_and_the_narrowest_wins():
    template = build(
        "4000,4999,PL.REV,PL.REV.OTHER\n4000,4009,PL.REV.SERVICES,PL.REV.SERVICES\n",
    )
    assert template.match("4005", "").line_code == "PL.REV.SERVICES"
    assert template.match("4010", "").line_code == "PL.REV.OTHER"


@pytest.mark.parametrize(
    ("name", "line"),
    [("Bank charges", "PL.ADMIN.BANK"), ("Sales tax", "BS.CL.VAT"), ("Petty cash", "BS.CA.CASH")],
)
def test_a_longer_phrase_wins_even_without_a_code_range(name, line):
    match = TEMPLATE.match("X1", name)
    assert match.line_code == line
    assert match.reason is MatchReason.DESCRIPTION_ONLY


@pytest.mark.parametrize(
    ("code", "name"),
    [
        ("0050", "Motor vehicles dep'n"),
        ("0050", "Motor vehicles accum. depn"),
        ("0050", "Acc dep - motor vehicles"),
        ("0020", "Plant and machinery - provision"),
        ("0011", "Goodwill impairment"),
        ("0010", "Goodwill write off"),
        ("1101", "Debtors provision"),
        ("1101", "Debtors - doubtful"),
        ("7900", "Bank interest"),
    ],
)
def test_contra_and_two_way_wording_is_never_preselected(code, name):
    assert TEMPLATE.match(code, name).confidence < PRESELECT


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("liabilities", "liability"),
        ("losses", "loss"),
        ("taxes", "tax"),
        ("charges", "charge"),
        ("assets", "asset"),
        ("gas", "gas"),
        ("bonus", "bonus"),
        ("basis", "basis"),
        ("loss", "loss"),
        ("fees", "fee"),
        ("bus", "bus"),
    ],
)
def test_singular_folds_regular_plurals_only(word, expected):
    assert singular(word) == expected


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("Other current liabilities", "BS.CL.OTHER"),
        ("Accrued liability", "BS.CL.ACCRUALS"),
        ("Bank charge", "PL.ADMIN.BANK"),
    ],
)
def test_a_singular_name_matches_a_plural_phrase_and_back(name, line):
    assert TEMPLATE.match("", name).line_code == line
