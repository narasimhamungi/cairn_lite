"""Balances that run the wrong way for their line, shown on the other side."""

from decimal import Decimal

import pytest
from analysis_support import TB_ROWS, TRUTH, make_dataset

from cairn_core.analysis.config import ADJUSTMENT_LEDGER
from cairn_core.analysis.inputs import SourceRow
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.reclassify import WRONG_WAY, Reclassification, reclassifications
from cairn_core.analysis.statements import build_statements
from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.suggest import ApprovalPolicy, SourceAccount, suggest_mappings
from cairn_core.mapping.template import load_uk_sme_template
from cairn_core.mapping.validate import MappingLine

CHART = load_standard_chart()
MONTHS = ("2026-01", "2026-02")


def rows(*extra):
    base = [
        SourceRow("main", "T1", period, code, name, Decimal(debit or 0) - Decimal(credit or 0))
        for period, code, name, debit, credit in TB_ROWS
    ]
    return [*base, *(SourceRow("main", "T1", *row) for row in extra)]


def lines(**extra):
    return [MappingLine(code, line, "main") for code, line in {**TRUTH, **extra}.items()]


def statements(extra_rows, extra_lines):
    return build_statements(rows(*extra_rows), [], lines(**extra_lines), CHART, MONTHS, "2026-02")


def test_every_line_moves_to_a_postable_line_on_the_other_side():
    for code, shown_as in WRONG_WAY.items():
        line, other = CHART.line(code), CHART.line(shown_as)
        assert line.is_postable and other.is_postable
        assert line.natural_sign == -other.natural_sign


def test_a_tax_account_in_debit_is_shown_as_recoverable():
    # Corporation tax paid on account exceeds the charge: 300 is due back.
    result = statements(
        [("2026-02", "2300", "Corporation tax", Decimal(300)),
         ("2026-02", "1200", "Bank current account", Decimal(-300))],
        {"2300": "BS.CL.CORPORATION_TAX"},
    )  # fmt: skip
    assert result.balance_sheet["BS.CL.CORPORATION_TAX"] == 0
    assert result.balance_sheet["BS.CA.TAX_RECEIVABLE"] == Decimal(300)
    assert result.balance_sheet["BS.CA"] == Decimal(13500)
    assert result.balance_check == 0
    assert result.reclassified == (
        Reclassification(
            "main", "2300", "BS.CL.CORPORATION_TAX", "BS.CA.TAX_RECEIVABLE", Decimal(300)
        ),
    )


def test_an_overdrawn_bank_account_is_an_overdraft():
    result = statements(
        [("2026-02", "1210", "Second bank", Decimal(-800)),
         ("2026-02", "1100", "Trade debtors", Decimal(800))],
        {"1210": "BS.CA.BANK", "1100": "BS.CA.RECEIVABLES"},
    )  # fmt: skip
    assert result.balance_sheet["BS.CA.BANK"] == Decimal(13500)
    assert result.balance_sheet["BS.CL.OVERDRAFT"] == Decimal(-800)
    assert [item.account_code for item in result.reclassified] == ["1210"]


def test_each_account_is_judged_on_its_own_balance():
    # Two suppliers: one owed 1,000, one overpaid by 200. They are not netted.
    result = statements(
        [("2026-02", "2100", "Supplier A", Decimal(-1000)),
         ("2026-02", "2101", "Supplier B", Decimal(200)),
         ("2026-02", "1200", "Bank current account", Decimal(800))],
        {"2100": "BS.CL.PAYABLES", "2101": "BS.CL.PAYABLES"},
    )  # fmt: skip
    assert result.balance_sheet["BS.CL.PAYABLES"] == Decimal(-1000)
    assert result.balance_sheet["BS.CA.OTHER_RECEIVABLES"] == Decimal(200)


@pytest.mark.parametrize(
    ("line_code", "amount"),
    [
        ("BS.CL.CORPORATION_TAX", Decimal(-300)),  # the right way
        ("BS.NCL.BORROWINGS", Decimal(300)),  # no clear opposite
        ("BS.CL.SUSPENSE", Decimal(300)),  # runs either way
    ],
)
def test_other_balances_stay_where_they_are_mapped(line_code, amount):
    result = statements(
        [("2026-02", "2300", "Account", amount),
         ("2026-02", "1200", "Bank current account", -amount)],
        {"2300": line_code},
    )  # fmt: skip
    assert result.balance_sheet[line_code] == amount
    assert result.reclassified == ()


def test_a_balance_that_nets_to_nothing_does_not_move():
    moved = reclassifications(
        [SourceRow("main", "T1", "2026-01", "2300", "Tax", Decimal(5)),
         SourceRow("main", "T1", "2026-02", "2300", "Tax", Decimal(-5))],
        {("main", "2300"): "BS.CL.CORPORATION_TAX"},
        CHART,
    )  # fmt: skip
    assert moved == ()


def test_an_adjustment_never_moves():
    # An adjustment that reduces accruals changes the line, not an account's balance.
    moved = reclassifications(
        [SourceRow(ADJUSTMENT_LEDGER, "T1", "2026-02", "ADJ1", "", Decimal(400))],
        {(ADJUSTMENT_LEDGER, "ADJ1"): "BS.CL.ACCRUALS"},
        CHART,
    )
    assert moved == ()


def test_a_run_notes_each_moved_account_without_blocking(tmp_path):
    tb = [*TB_ROWS,
          ("2026-02", "2300", "Corporation tax", "300", ""),
          ("2026-02", "1210", "Deposit account", "", "300")]  # fmt: skip
    decisions = {**TRUTH, "2300": "BS.CL.CORPORATION_TAX", "1210": "BS.CA.BANK"}
    folder = make_dataset(tmp_path, tb_rows=tb, decisions=decisions)
    result = run_folder(folder)
    assert result.approved and result.statements is not None
    notes = [item for item in result.packs.findings if item.code == "reclassified"]
    assert [(n.account_code, n.line_code, n.amount, n.blocks) for n in notes] == [
        ("1210", "BS.CL.OVERDRAFT", Decimal(-300), False),
        ("2300", "BS.CA.TAX_RECEIVABLE", Decimal(300), False),
    ]
    assert result.statements.balance_sheet["BS.CA.TAX_RECEIVABLE"] == Decimal(300)


@pytest.mark.parametrize(
    "name",
    [
        "Director current account",
        "Directors' current accounts",
        "Director's current account",
        "Directors loan account",
    ],
)
def test_a_directors_account_is_one_liability_line_and_never_cash(name):
    # Chart v6: a debit balance is shown as a loan to the director, so one line is enough,
    # and "current account" alone no longer makes it cash at bank.
    account = SourceAccount("A1", name, Decimal(0), account_type="Balance Sheet")
    (found,) = suggest_mappings(
        [account],
        chart=CHART,
        template=load_uk_sme_template(CHART),
        policy=ApprovalPolicy(material_amount=Decimal(10**12)),
    )
    assert found.line_code == "BS.CL.DIRECTOR_LOANS"
