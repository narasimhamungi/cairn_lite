"""A ledger's own account type and group heading as mapping evidence."""

from decimal import Decimal

import pytest

from cairn_core.mapping.account_type import type_lines
from cairn_core.mapping.chart import Statement, load_standard_chart
from cairn_core.mapping.suggest import (
    ApprovalPolicy,
    Band,
    CompanyRule,
    PriorMapping,
    SourceAccount,
    suggest_mappings,
)
from cairn_core.mapping.template import GROUP_ALONE, MatchReason, load_uk_sme_template

CHART = load_standard_chart()
TEMPLATE = load_uk_sme_template()
NO_RANGE = "X1"
POLICY = ApprovalPolicy(material_amount=Decimal(1000000))


def lines(text):
    found = type_lines(CHART, text)
    assert found is not None, text
    return found


def statements(found):
    return {CHART.line(code).statement for code in found}


@pytest.mark.parametrize("text", ["Profit and Loss", "Profit & Loss", "P&L", "Income Statement"])
def test_a_profit_and_loss_type_keeps_every_pl_line(text):
    found = lines(text)
    assert statements(found) == {Statement.PL}
    assert {"PL.REV.GOODS", "PL.ADMIN.OTHER", "PL.TAX.CURRENT"} <= found


@pytest.mark.parametrize("text", ["Balance Sheet", "Statement of financial position", "BS"])
def test_a_balance_sheet_type_keeps_every_bs_line(text):
    found = lines(text)
    assert statements(found) == {Statement.BS}
    assert {"BS.CA.BANK", "BS.NCL.LEASES", "BS.EQUITY.RETAINED"} <= found


@pytest.mark.parametrize(
    ("text", "kept", "dropped"),
    [
        ("Current Liabilities", "BS.CL.LEASES", "BS.NCL.LEASES"),
        ("Other Current Liabilities", "BS.CL.OTHER", "BS.CA.OTHER_RECEIVABLES"),
        ("Long Term Liabilities", "BS.NCL.LEASES", "BS.CL.LEASES"),
        ("Non-current liability", "BS.NCL.BORROWINGS", "BS.CL.BORROWINGS"),
        ("Current Asset", "BS.CA.INVESTMENTS", "BS.NCA.INVESTMENTS"),
        ("Fixed Assets", "BS.NCA.ACC_DEPRECIATION", "BS.CA.BANK"),
        ("Equity", "BS.EQUITY.SHARE_CAPITAL", "BS.CL.PAYABLES"),
        ("Liabilities and Owners Equity", "BS.EQUITY.RETAINED", "BS.CA.BANK"),
        ("Revenue", "PL.REV.GOODS", "PL.ADMIN.OTHER"),
        ("Other Income", "PL.FINANCE.INCOME", "PL.STAFF.WAGES"),
        ("Expenses", "PL.ADMIN.OTHER", "PL.REV.GOODS"),
        ("Cost of Goods Sold", "PL.COGS.MATERIALS", "BS.CA.INVENTORY"),
    ],
)
def test_a_class_type_keeps_lines_of_that_kind(text, kept, dropped):
    found = lines(text)
    assert kept in found
    assert dropped not in found


def test_net_gain_and_loss_lines_are_kept_for_income_and_expense_types():
    for text in ("Income", "Expense"):
        assert "PL.NON_OP" in lines(text)


def test_a_statement_and_a_class_together_narrow_both_ways():
    assert lines("Balance Sheet - Current Liabilities") == lines("Current Liabilities")


@pytest.mark.parametrize("text", ["", "Bank", "Operating account", "Balance Sheet Expenses"])
def test_a_type_cairn_cannot_read_constrains_nothing(text):
    assert type_lines(CHART, text) is None


def test_the_type_rules_out_a_name_from_the_other_statement():
    assert TEMPLATE.match(NO_RANGE, "Equipment").line_code == "BS.NCA.FIXTURES"
    match = TEMPLATE.match(NO_RANGE, "Equipment", allowed=lines("Profit and Loss"))
    assert (match.line_code, match.reason) == (None, MatchReason.NO_MATCH)


def test_the_group_heading_is_used_when_the_name_names_no_allowed_line():
    match = TEMPLATE.match(
        NO_RANGE, "Equipment", group="Depreciation", allowed=lines("Profit and Loss")
    )
    assert (match.line_code, match.reason, match.confidence) == (
        "PL.DA.DEPRECIATION",
        MatchReason.GROUP_ONLY,
        GROUP_ALONE,
    )


def test_the_group_heading_never_overrides_the_name():
    assert TEMPLATE.match(NO_RANGE, "Equipment", group="Depreciation").line_code == (
        "BS.NCA.FIXTURES"
    )
    assert TEMPLATE.match(NO_RANGE, "Commissions", group="Marketing").line_code == (
        "PL.SELLING.COMMISSION"
    )


def test_the_group_heading_chooses_among_the_names_lines():
    match = TEMPLATE.match(NO_RANGE, "Interest payable", group="Accruals")
    assert (match.line_code, match.reason) == ("BS.CL.ACCRUALS", MatchReason.DESCRIPTION_ONLY)


def test_the_type_settles_a_name_with_two_meanings():
    pl = TEMPLATE.match(NO_RANGE, "Interest Payable", allowed=lines("Profit and Loss"))
    bs = TEMPLATE.match(NO_RANGE, "Interest Payable", allowed=lines("Balance Sheet"))
    assert (pl.line_code, bs.line_code) == ("PL.FINANCE.INTEREST", "BS.CL.ACCRUALS")
    leases = TEMPLATE.match(NO_RANGE, "Lease liabilities", allowed=lines("Current Liabilities"))
    assert leases.line_code == "BS.CL.LEASES"


def test_a_code_range_the_type_rules_out_is_ignored():
    assert TEMPLATE.match("4000", "Equipment").reason is MatchReason.RANGE_DESCRIPTION_DISAGREE
    match = TEMPLATE.match("4000", "Equipment", allowed=lines("Fixed Assets"))
    assert (match.line_code, match.reason) == ("BS.NCA.FIXTURES", MatchReason.DESCRIPTION_ONLY)


def suggest(account, **kwargs):
    (found,) = suggest_mappings([account], chart=CHART, template=TEMPLATE, policy=POLICY, **kwargs)
    return found


def test_a_company_rule_against_the_type_is_not_preselected():
    rule = CompanyRule("PL.ADMIN.OTHER", phrase="equipment")
    plain = suggest(SourceAccount(NO_RANGE, "Equipment", Decimal(10)), company_rules=[rule])
    typed = suggest(
        SourceAccount(NO_RANGE, "Equipment", Decimal(10), account_type="Fixed Assets"),
        company_rules=[rule],
    )
    assert plain.preselected and plain.band is Band.BATCH_CONFIRM
    assert typed.line_code == "PL.ADMIN.OTHER"
    assert not typed.preselected and typed.band is Band.USER_PICKS


def test_exact_reuse_is_not_second_guessed_by_the_type():
    prior = PriorMapping(NO_RANGE, "Equipment", "PL.ADMIN.OTHER")
    found = suggest(
        SourceAccount(NO_RANGE, "Equipment", Decimal(10), account_type="Fixed Assets"),
        prior=[prior],
    )
    assert (found.line_code, found.band) == ("PL.ADMIN.OTHER", Band.AUTO_ACCEPT)


def test_the_suggestion_reads_the_type_and_group_of_each_account():
    found = suggest(
        SourceAccount(
            NO_RANGE,
            "Equipment",
            Decimal(10),
            account_type="Profit and Loss",
            account_group="Depreciation",
        )
    )
    assert (found.line_code, found.reason) == ("PL.DA.DEPRECIATION", MatchReason.GROUP_ONLY)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("Prepaid Expenses", "BS.CA.PREPAYMENTS"),
        ("Accrued Expenses", "BS.CL.ACCRUALS"),
        ("Unearned Revenue", "BS.CL.DEFERRED_INCOME"),
        ("Income Tax Payable", "BS.CL.CORPORATION_TAX"),
        ("Sales Tax Payable", "BS.CL.VAT"),
        ("Profit and Loss Reserve", "BS.EQUITY.RETAINED"),
        ("Deferred tax asset", "BS.NCA.DEFERRED_TAX"),
    ],
)
def test_a_balance_sheet_type_that_mentions_income_or_expense_stays_on_the_balance_sheet(
    text, line
):
    found = lines(text)
    assert line in found
    assert statements(found) == {Statement.BS}


@pytest.mark.parametrize("text", ["Statement of Comprehensive Income", "Net Income"])
def test_other_names_for_the_income_statement_keep_expense_lines(text):
    assert {"PL.ADMIN.OTHER", "PL.REV.GOODS"} <= lines(text)


@pytest.mark.parametrize(
    "text", ["Current Portion of Long Term Liabilities", "Current maturities of long-term debt"]
)
def test_the_current_portion_of_long_term_debt_is_current(text):
    found = lines(text)
    assert "BS.CL.BORROWINGS" in found
    assert "BS.NCL.BORROWINGS" not in found


def test_a_type_that_says_both_current_and_long_term_does_not_choose():
    found = lines("Long Term Current Liabilities")
    assert {"BS.CL.BORROWINGS", "BS.NCL.BORROWINGS"} <= found


@pytest.mark.parametrize("text", ["Cost of Sales", "Cost of Goods Sold", "Direct Costs"])
def test_cost_of_sales_keeps_only_cost_of_sales_lines(text):
    found = lines(text)
    assert "PL.COGS.MATERIALS" in found
    assert {"PL.REV.GOODS", "PL.TAX.CURRENT", "PL.ADMIN.OTHER"}.isdisjoint(found)


def test_kinds_from_both_statements_with_no_statement_named_say_nothing():
    assert type_lines(CHART, "Capital Expenditure") is None


def test_a_heading_that_agrees_with_a_code_range_is_not_preselected():
    match = TEMPLATE.match(
        "8000", "Equipment", group="Depreciation", allowed=lines("Profit and Loss")
    )
    assert (match.line_code, match.reason, match.confidence) == (
        "PL.DA.DEPRECIATION",
        MatchReason.GROUP_ONLY,
        GROUP_ALONE,
    )


def test_a_range_default_the_type_rules_out_is_not_suggested():
    assert TEMPLATE.match("4000", "Zzq").line_code == "PL.REV.OTHER"
    match = TEMPLATE.match("4000", "Zzq", allowed=frozenset({"PL.REV.GOODS"}))
    assert (match.line_code, match.reason) == (None, MatchReason.RANGE_ONLY)
