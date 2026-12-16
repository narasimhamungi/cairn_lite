"""Account names seen in the first outside data: SEC filings and a public teaching GL.

Each case was wrong or had no suggestion on chart v1. A code outside the UK nominal ranges
is used, so only the description decides.
"""

import pytest

from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.template import MatchReason, load_uk_sme_template

TEMPLATE = load_uk_sme_template()
NO_RANGE = "X1"


@pytest.mark.parametrize(
    ("name", "line"),
    [
        # A shorter phrase inside the name used to win.
        ("Deferred income taxes (asset)", "BS.NCA.DEFERRED_TAX"),
        ("Deferred income taxes (liability)", "BS.NCL.DEFERRED_TAX"),
        ("Accrued income taxes", "BS.CL.CORPORATION_TAX"),
        ("Gain/Loss on Sales of Asset", "PL.OTHER_OP.DISPOSALS"),
        ("Sales Return", "PL.REV.RETURNS"),
        ("Other (income) expense, net", "PL.NON_OP"),
        ("Allowance for Bad Debt", "BS.CA.BAD_DEBT_PROVISION"),
        ("Accumulated other comprehensive loss", "BS.EQUITY.OTHER"),
        # US terms with no suggestion.
        ("Accrued liabilities", "BS.CL.ACCRUALS"),
        ("Short-term debt", "BS.CL.BORROWINGS"),
        ("Current portion of long-term debt", "BS.CL.BORROWINGS"),
        ("Current Installments of Long-term Debt", "BS.CL.BORROWINGS"),
        ("Long-term debt", "BS.NCL.BORROWINGS"),
        ("Long Term Obligations", "BS.NCL.BORROWINGS"),
        ("Property, plant and equipment, net", "BS.NCA.PPE"),
        ("Interest expense, net", "PL.FINANCE.INTEREST"),
        ("Interest Income", "PL.FINANCE.INCOME"),
        ("Provision for income taxes", "PL.TAX.CURRENT"),
        ("Taxation", "PL.TAX.CURRENT"),
        ("Amortization of Intangible Assets", "PL.DA.AMORTISATION"),
        ("Exchange Loss/Gain", "PL.OTHER_OP.FX"),
        ("Advertisements", "PL.SELLING.MARKETING"),
        ("Professional Services", "PL.ADMIN.LEGAL"),
        ("Other Expenses", "PL.ADMIN.OTHER"),
        ("Securities", "BS.CA.INVESTMENTS"),
        ("Cash at Bank", "BS.CA.BANK"),
        ("Common stock", "BS.EQUITY.SHARE_CAPITAL"),
        ("Additional paid-in capital", "BS.EQUITY.SHARE_PREMIUM"),
        ("Treasury stock", "BS.EQUITY.OTHER"),
        ("Cost of goods sold", "PL.COGS.OTHER"),
    ],
)
def test_a_real_account_name_gets_the_right_line(name, line):
    match = TEMPLATE.match(NO_RANGE, name)
    assert (match.line_code, match.reason) == (line, MatchReason.DESCRIPTION_ONLY)


@pytest.mark.parametrize(
    ("name", "choices"),
    [
        # In a UK P&L "interest payable" is the expense; in a US balance sheet a liability.
        ("Interest Payable", {"PL.FINANCE.INTEREST", "BS.CL.ACCRUALS"}),
        ("Interest receivable", {"PL.FINANCE.INCOME", "BS.CA.OTHER_RECEIVABLES"}),
        # Without "asset" or "liability" the name cannot say which side it is on.
        ("Deferred income taxes", {"BS.NCA.DEFERRED_TAX", "BS.NCL.DEFERRED_TAX"}),
    ],
)
def test_a_name_with_two_meanings_is_left_for_the_user(name, choices):
    match = TEMPLATE.match(NO_RANGE, name)
    assert match.line_code is None
    assert match.reason is MatchReason.AMBIGUOUS_DESCRIPTION
    assert set(match.alternatives) == choices


def test_chart_v1_keeps_its_own_phrases():
    v1 = load_uk_sme_template(load_standard_chart("cairn_std_v1"))
    assert v1.chart.chart_id == "cairn_std_v1"
    assert v1.match(NO_RANGE, "Accrued income taxes").line_code == "BS.CA.ACCRUED_INCOME"


def test_a_uk_name_still_gets_its_uk_line():
    assert TEMPLATE.match(NO_RANGE, "Accrued income").line_code == "BS.CA.ACCRUED_INCOME"
    assert TEMPLATE.match(NO_RANGE, "Deferred income").line_code == "BS.CL.DEFERRED_INCOME"
    assert TEMPLATE.match(NO_RANGE, "Sales").line_code == "PL.REV.GOODS"
    assert (
        TEMPLATE.match(NO_RANGE, "Other taxation and social security").line_code
        == "BS.CL.PAYROLL_TAX"
    )
