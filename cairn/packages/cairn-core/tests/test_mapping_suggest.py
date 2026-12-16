"""The mapping cascade (07 section 5): exact reuse, company rules, template rules, and bands."""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.suggest import (
    ApprovalPolicy,
    Band,
    CompanyRule,
    Layer,
    MappingError,
    PriorMapping,
    SourceAccount,
    SuggestReason,
    suggest_mappings,
)
from cairn_core.mapping.template import MatchReason, load_uk_sme_template

CHART = load_standard_chart()
TEMPLATE = load_uk_sme_template(CHART)
POLICY = ApprovalPolicy(material_amount=Decimal("10000"))
SMALL = Decimal(0)
BIG = Decimal("-250000")


def account(code: str, name: str, activity: Decimal = SMALL) -> SourceAccount:
    return SourceAccount(code=code, name=name, activity=activity)


def suggest(*accounts, prior=(), rules=(), policy=POLICY):
    return suggest_mappings(
        accounts, chart=CHART, template=TEMPLATE, policy=policy, prior=prior, company_rules=rules
    )


def one(*args, **kwargs):
    (result,) = suggest(*args, **kwargs)
    return result


PRIOR_RENT = PriorMapping(code="7100", name="Rent", line_code="PL.PREMISES.RENT")


def test_exact_reuse_of_an_approved_mapping_auto_accepts_an_immaterial_account():
    result = one(account("7100", "Rent"), prior=[PRIOR_RENT])
    assert result.line_code == "PL.PREMISES.RENT"
    assert result.layer is Layer.EXACT_REUSE
    assert result.confidence == 1.0
    assert result.band is Band.AUTO_ACCEPT
    assert result.preselected


def test_a_material_account_always_needs_explicit_confirmation():
    result = one(account("7100", "Rent", BIG), prior=[PRIOR_RENT])
    assert result.is_material
    assert result.band is Band.EXPLICIT_CONFIRM
    assert result.preselected


def test_materiality_uses_the_size_of_the_activity_whatever_its_sign():
    at_threshold = one(account("7100", "Rent", Decimal("-10000")), prior=[PRIOR_RENT])
    below = one(account("7100", "Rent", Decimal("9999.99")), prior=[PRIOR_RENT])
    assert at_threshold.is_material
    assert not below.is_material


def test_a_zero_threshold_makes_every_account_material():
    result = one(
        account("7100", "Rent", Decimal(0)),
        prior=[PRIOR_RENT],
        policy=ApprovalPolicy(material_amount=Decimal(0)),
    )
    assert result.band is Band.EXPLICIT_CONFIRM


def test_exact_reuse_ignores_case_and_spacing_only():
    assert one(account("7100", "  RENT "), prior=[PRIOR_RENT]).layer is Layer.EXACT_REUSE
    assert one(account("7100", "Rent."), prior=[PRIOR_RENT]).layer is not Layer.EXACT_REUSE


def test_exact_reuse_needs_the_same_code_verbatim():
    assert one(account("07100", "Rent"), prior=[PRIOR_RENT]).layer is not Layer.EXACT_REUSE


def test_a_renamed_account_falls_through_and_keeps_its_history():
    result = one(account("7100", "Rates"), prior=[PRIOR_RENT])
    assert result.layer is Layer.TEMPLATE
    assert result.line_code == "PL.PREMISES.RATES"
    assert result.previous_line == "PL.PREMISES.RENT"
    assert result.confidence < POLICY.preselect
    assert "PL.PREMISES.RENT" in result.alternatives


def test_a_renamed_account_that_still_lands_on_its_old_line_keeps_its_confidence():
    prior = PriorMapping(code="7100", name="Rent of office", line_code="PL.PREMISES.RENT")
    result = one(account("7100", "Rent"), prior=[prior])
    assert result.line_code == "PL.PREMISES.RENT"
    assert result.band is Band.BATCH_CONFIRM


def test_a_prior_mapping_to_a_retired_line_is_not_reused():
    prior = PriorMapping(code="7100", name="Rent", line_code="RETIRED.LINE")
    result = one(account("7100", "Rent"), prior=[prior])
    assert result.layer is Layer.TEMPLATE
    assert result.previous_line == "RETIRED.LINE"
    assert result.confidence < POLICY.preselect


def test_a_company_code_range_rule_is_preselected_for_batch_confirmation():
    rule = CompanyRule(line_code="PL.REV.SERVICES", low="4000", high="4099")
    result = one(account("4050", "Sales"), rules=[rule])
    assert result.layer is Layer.COMPANY_RULE
    assert result.line_code == "PL.REV.SERVICES"
    assert result.band is Band.BATCH_CONFIRM
    assert result.confidence < 0.98


def test_a_company_phrase_rule_matches_whole_words():
    rule = CompanyRule(line_code="PL.ADMIN.IT", phrase="cloud hosting")
    assert one(account("X", "AWS cloud hosting"), rules=[rule]).layer is Layer.COMPANY_RULE
    assert one(account("X", "Cloudy hostings"), rules=[rule]).layer is not Layer.COMPANY_RULE


def test_a_rule_with_a_range_and_a_phrase_needs_both():
    rule = CompanyRule(line_code="PL.ADMIN.IT", low="7500", high="7599", phrase="hosting")
    assert one(account("7510", "Hosting"), rules=[rule]).layer is Layer.COMPANY_RULE
    assert one(account("7610", "Hosting"), rules=[rule]).layer is not Layer.COMPANY_RULE
    assert one(account("7510", "Phones"), rules=[rule]).layer is not Layer.COMPANY_RULE


def test_conflicting_company_rules_leave_the_choice_to_the_user():
    rules = [
        CompanyRule(line_code="PL.REV.SERVICES", low="4000", high="4999"),
        CompanyRule(line_code="PL.REV.RECURRING", phrase="subscriptions"),
    ]
    result = one(account("4100", "Subscriptions"), rules=rules)
    assert result.layer is Layer.COMPANY_RULE
    assert result.reason is SuggestReason.COMPANY_RULES_CONFLICT
    assert result.line_code is None
    assert result.band is Band.USER_PICKS
    assert not result.preselected
    assert set(result.alternatives) == {"PL.REV.SERVICES", "PL.REV.RECURRING"}


def test_two_rules_for_the_same_line_do_not_conflict():
    rules = [
        CompanyRule(line_code="PL.REV.SERVICES", low="4000", high="4999"),
        CompanyRule(line_code="PL.REV.SERVICES", phrase="fees"),
    ]
    assert one(account("4100", "Fees"), rules=rules).reason is SuggestReason.COMPANY_RULE


def test_a_company_rule_outranks_the_template():
    rule = CompanyRule(line_code="PL.REV.SERVICES", phrase="sales")
    assert one(account("4000", "Sales"), rules=[rule]).line_code == "PL.REV.SERVICES"


def test_exact_reuse_outranks_a_company_rule():
    rule = CompanyRule(line_code="PL.ADMIN.OTHER", phrase="rent")
    assert one(account("7100", "Rent"), prior=[PRIOR_RENT], rules=[rule]).layer is Layer.EXACT_REUSE


def test_the_template_is_the_last_layer():
    result = one(account("4000", "Sales"))
    assert result.layer is Layer.TEMPLATE
    assert result.reason is MatchReason.RANGE_AND_DESCRIPTION_AGREE
    assert result.band is Band.BATCH_CONFIRM


def test_a_template_hint_is_not_preselected():
    result = one(account("200", "Rent"))
    assert result.line_code == "PL.PREMISES.RENT"
    assert result.band is Band.USER_PICKS
    assert not result.preselected


def test_an_account_nothing_recognises_is_unmapped():
    result = one(account("ZZ9", "Plural Z Alpha"))
    assert result.line_code is None
    assert result.layer is None
    assert result.reason is SuggestReason.NO_SUGGESTION
    assert result.band is Band.UNMAPPED


def test_results_follow_the_input_order():
    results = suggest(account("4000", "Sales"), account("7100", "Rent"))
    assert [result.account_code for result in results] == ["4000", "7100"]


def test_a_suggestion_does_not_carry_the_account_name():
    result = one(account("2300", "Loan from J Smith"))
    assert "Smith" not in repr(result)


@pytest.mark.parametrize(
    "rule",
    [
        CompanyRule(line_code="PL.REV"),
        CompanyRule(line_code="PL.REV", phrase="sales"),
        CompanyRule(line_code="NOPE", phrase="sales"),
        CompanyRule(line_code="PL.REV.GOODS", low="4999", high="4000"),
        CompanyRule(line_code="PL.REV.GOODS", low="4000"),
        CompanyRule(line_code="PL.REV.GOODS", low="4000", high="49999"),
        CompanyRule(line_code="PL.REV.GOODS", low="4a00", high="4999"),
        CompanyRule(line_code="PL.REV.GOODS", phrase=" - "),
    ],
)
def test_a_malformed_company_rule_is_refused(rule):
    with pytest.raises(MappingError):
        suggest(account("4000", "Sales"), rules=[rule])


def test_duplicate_account_codes_are_refused():
    with pytest.raises(MappingError, match="4000"):
        suggest(account("4000", "Sales"), account("4000", "Sales"))


def test_duplicate_prior_mappings_are_refused():
    with pytest.raises(MappingError, match="7100"):
        suggest(account("7100", "Rent"), prior=[PRIOR_RENT, PRIOR_RENT])


@pytest.mark.parametrize("activity", [Decimal("NaN"), Decimal("Infinity"), Decimal("sNaN")])
def test_an_account_with_a_non_finite_activity_is_refused(activity):
    with pytest.raises(MappingError):
        account("4000", "Sales", activity)


def test_an_account_without_a_code_is_refused():
    with pytest.raises(MappingError):
        account("", "Sales")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"material_amount": Decimal("-1")},
        {"material_amount": Decimal("NaN")},
        {"material_amount": Decimal(1), "preselect": 0.99},
        {"material_amount": Decimal(1), "auto_accept": 1.01},
        {"material_amount": Decimal(1), "preselect": 0.0},
    ],
)
def test_an_inconsistent_policy_is_refused(kwargs):
    with pytest.raises(MappingError):
        ApprovalPolicy(**kwargs)


CODES = st.sampled_from(["4000", "7100", "1200", "200", "0051", "9999", "X1"])
NAMES = st.sampled_from(["Sales", "Rent", "Bank", "Rent and rates", "", "Depreciation", "Misc"])


@given(
    st.lists(
        st.tuples(CODES, NAMES, st.decimals(-(10**6), 10**6, places=2)),
        max_size=8,
        unique_by=lambda item: item[0],
    ),
    st.lists(
        st.tuples(CODES, NAMES, st.sampled_from(sorted(CHART.postable_codes))),
        max_size=4,
        unique_by=lambda item: item[0],
    ),
)
def test_band_rules_hold_for_any_input(accounts, priors):
    results = suggest(
        *(account(code, name, activity) for code, name, activity in accounts),
        prior=[PriorMapping(code, name, line) for code, name, line in priors],
    )
    for result in results:
        if result.band is Band.AUTO_ACCEPT:
            assert result.layer is Layer.EXACT_REUSE
            assert not result.is_material
        if result.is_material and result.preselected:
            assert result.band is Band.EXPLICIT_CONFIRM
        assert result.preselected == (
            result.line_code is not None and result.confidence >= POLICY.preselect
        )
        if result.line_code is not None:
            assert result.line_code in CHART.postable_codes


def test_an_amount_against_the_lines_natural_sign_is_not_preselected():
    debit_creditor = one(account("2100", "Creditors control account", Decimal("500")))
    credit_sales = one(account("4000", "Sales", Decimal("-500")))
    debit_sales = one(account("4000", "Sales", Decimal("500")))
    assert debit_creditor.line_code == "BS.CL.PAYABLES"
    assert not debit_creditor.preselected
    assert credit_sales.band is Band.BATCH_CONFIRM
    assert not debit_sales.preselected


def test_a_contra_line_is_not_penalised_for_running_its_natural_way():
    result = one(account("0051", "Accumulated depreciation", Decimal("-900")))
    assert result.line_code == "BS.NCA.ACC_DEPRECIATION"
    assert result.preselected


def test_only_exact_reuse_auto_accepts_whatever_the_policy():
    loose = ApprovalPolicy(material_amount=Decimal(1000), auto_accept=0.9, preselect=0.5)
    rule = CompanyRule(line_code="PL.ADMIN.IT", phrase="hosting")
    assert one(account("1200", "Bank current account"), policy=loose).band is Band.BATCH_CONFIRM
    assert one(account("X", "Hosting"), rules=[rule], policy=loose).band is Band.BATCH_CONFIRM
    assert one(account("7100", "Rent"), prior=[PRIOR_RENT], policy=loose).band is Band.AUTO_ACCEPT


def test_a_company_rule_the_template_contradicts_is_not_preselected():
    rule = CompanyRule(line_code="PL.PREMISES.RENT", phrase="rent")
    result = one(account("7100", "Rent received"), rules=[rule])
    assert result.line_code == "PL.PREMISES.RENT"
    assert result.layer is Layer.COMPANY_RULE
    assert not result.preselected


def test_a_material_account_with_a_weak_suggestion_is_the_users_pick():
    result = one(account("200", "Rent", BIG))
    assert result.is_material
    assert result.band is Band.USER_PICKS
    assert not result.preselected


def test_a_large_closing_balance_makes_an_account_material():
    item = SourceAccount(
        code="1200", name="Bank", activity=Decimal(0), closing_balance=Decimal("50000")
    )
    (result,) = suggest(item)
    assert result.is_material


def test_a_company_rule_does_not_show_its_phrase_in_logs():
    assert "Smith" not in repr(CompanyRule(line_code="PL.ADMIN.IT", phrase="J Smith consulting"))


def test_a_retired_prior_line_is_not_offered_as_an_alternative():
    prior = PriorMapping(code="7100", name="Rent", line_code="RETIRED.LINE")
    result = one(account("7100", "Rates"), prior=[prior])
    assert result.previous_line == "RETIRED.LINE"
    assert "RETIRED.LINE" not in result.alternatives


def test_a_credit_balance_on_the_debtors_control_code_is_not_preselected():
    result = one(account("1100", "Debtors provision", Decimal("-400")))
    assert result.line_code == "BS.CA.RECEIVABLES"
    assert not result.preselected


def test_a_phrase_rule_on_the_same_words_as_the_template_is_the_companys_decision():
    rule = CompanyRule(line_code="PL.REV.SERVICES", phrase="sales")
    result = one(account("X", "Sales"), rules=[rule])
    assert result.line_code == "PL.REV.SERVICES"
    assert result.preselected


def test_a_two_way_line_is_preselected_whichever_way_the_account_runs():
    rules = [CompanyRule("PL.OTHER_OP.FX", phrase="exchange")]
    for amount in ("500", "-500"):
        found = one(account("X1", "Exchange differences", Decimal(amount)), rules=rules)
        assert (found.line_code, found.preselected) == ("PL.OTHER_OP.FX", True)
    one_way = one(
        account("X1", "Exchange differences", Decimal("500")),
        rules=[CompanyRule("PL.OTHER_OP.INCOME", phrase="exchange")],
    )
    assert not one_way.preselected
