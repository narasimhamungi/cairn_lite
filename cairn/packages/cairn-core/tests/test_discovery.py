"""Dataset-kind and column-role suggestions (07 sections 2 and 4, 21 section 4.2).

The layouts here are written from general knowledge of accounting exports. They are not samples
from real files, so they show the rules work on these shapes and not that real exports match them.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import openpyxl
import pytest
from hypothesis import given
from hypothesis import strategies as st

from cairn_adapters.contract import (
    ColumnProfile,
    DatasetProfile,
    FileSourceProfile,
    Severity,
)
from cairn_adapters.registry import adapter_for
from cairn_core.data.discovery import (
    AUTO_ACCEPT_CONFIDENCE,
    AmountBasis,
    ColumnRole,
    DatasetKind,
    StructureSuggestion,
    TableLayout,
    suggest_structure,
)

PRESELECT = 0.80
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
TYPES = (
    "text",
    "number",
    "number_ambiguous",
    "number_comma_decimal",
    "date_iso",
    "date_dmy",
    "date_mdy",
    "date_ambiguous",
    "empty",
)


def dataset(*columns: tuple[str, str] | str, name: str = "data") -> DatasetProfile:
    """Columns as (name, type), or a bare name for a text column."""
    pairs = [(column, "text") if isinstance(column, str) else column for column in columns]
    return DatasetProfile(
        name=name,
        header_row=1,
        columns=tuple(
            ColumnProfile(column, position, kind, 10)
            for position, (column, kind) in enumerate(pairs)
        ),
        row_count=10,
        layout_fingerprint="fingerprint",
    )


def num(name: str) -> tuple[str, str]:
    return (name, "number")


def roles(result: StructureSuggestion) -> list[ColumnRole]:
    return [column.role for column in result.columns]


def codes(result: StructureSuggestion) -> set[str]:
    return {issue.code for issue in result.issues}


# --- Trial balances ---------------------------------------------------------------------------


def test_debit_and_credit_columns_are_a_trial_balance():
    result = suggest_structure(dataset("N/C", "Name", num("Debit"), num("Credit")))
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence >= PRESELECT
    assert result.layout is TableLayout.LONG
    assert roles(result) == [
        ColumnRole.ACCOUNT_CODE,
        ColumnRole.ACCOUNT_NAME,
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
    ]
    assert result.issues == ()


def test_generic_account_column_is_the_name_when_a_code_column_exists():
    result = suggest_structure(
        dataset(
            "Account",
            "Account Code",
            num("Debit"),
            num("Credit"),
            num("YTD Debit"),
            num("YTD Credit"),
        )
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert roles(result)[:2] == [ColumnRole.ACCOUNT_NAME, ColumnRole.ACCOUNT_CODE]
    assert roles(result)[2:] == [
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
    ]
    assert result.columns[4].amount_basis is AmountBasis.YTD_CUMULATIVE
    assert result.columns[2].amount_basis is AmountBasis.UNKNOWN
    assert "role_conflict" not in codes(result), "period and YTD columns do not compete"


def test_generic_account_column_is_the_code_when_a_name_column_exists():
    result = suggest_structure(dataset(num("Account"), "Description", num("Debit"), num("Credit")))
    assert roles(result)[:2] == [ColumnRole.ACCOUNT_CODE, ColumnRole.ACCOUNT_NAME]


def test_a_lone_generic_account_column_is_only_a_weak_suggestion():
    result = suggest_structure(dataset("Account", num("Debit"), num("Credit")))
    assert result.columns[0].role is ColumnRole.ACCOUNT_CODE
    assert result.columns[0].confidence < PRESELECT


def test_an_unnamed_first_column_beside_debit_and_credit_is_a_weak_account_name():
    result = suggest_structure(dataset("column_1", num("Debit"), num("Credit")))
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.columns[0].role is ColumnRole.ACCOUNT_NAME
    assert result.columns[0].confidence < PRESELECT


def test_opening_and_closing_balances_have_their_own_roles():
    result = suggest_structure(
        dataset(
            "Account Code",
            "Account Name",
            num("Opening Balance"),
            num("Debit"),
            num("Credit"),
            num("Closing Balance"),
        )
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert ColumnRole.OPENING_BALANCE in roles(result)
    assert ColumnRole.CLOSING_BALANCE in roles(result)


def test_opening_and_closing_balances_together_are_preselected_as_a_trial_balance():
    result = suggest_structure(
        dataset("Account Code", num("Opening Balance"), num("Closing Balance"))
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence >= PRESELECT


@pytest.mark.parametrize("column", ["Closing Balance", "Movement", "Balance"])
def test_one_balance_column_could_be_many_reports_so_is_not_preselected(column):
    """A balance sheet, a customer statement and an aged-debtors list look the same."""
    assert suggest_structure(dataset("Account Code", num(column))).confidence < PRESELECT


def test_a_signed_amount_alone_is_not_enough_to_preselect_a_trial_balance():
    result = suggest_structure(
        dataset("Account Code", "Account Name", ("Period", "date_iso"), num("Amount"))
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence < PRESELECT


def test_the_words_trial_balance_in_the_sheet_name_lift_a_signed_amount():
    result = suggest_structure(dataset("Account Code", num("Amount"), name="Trial Balance Mar"))
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence >= PRESELECT


def test_tb_as_a_word_counts_but_not_inside_another_word():
    assert (
        suggest_structure(dataset("Account Code", num("Amount"), name="TB 2026")).confidence
        >= PRESELECT
    )
    assert (
        suggest_structure(dataset("Account Code", num("Amount"), name="Outbound")).confidence
        < PRESELECT
    )


def test_a_debit_column_with_no_credit_column_is_reported():
    result = suggest_structure(dataset("Account Code", num("Debit")))
    assert "role_missing" in codes(result)
    assert result.confidence < PRESELECT


# --- Budgets ----------------------------------------------------------------------------------


def wide_budget(name: str = "Budget 2026") -> DatasetProfile:
    return dataset(
        "Account Code",
        "Cost Centre",
        *(num(month) for month in MONTHS),
        num("Total"),
        name=name,
    )


def test_months_across_under_a_budget_sheet_are_a_budget():
    result = suggest_structure(wide_budget())
    assert result.kind is DatasetKind.BUDGET
    assert result.confidence >= PRESELECT
    assert result.layout is TableLayout.MONTHS_ACROSS
    assert roles(result)[1] is ColumnRole.COST_CENTRE
    assert roles(result)[2:14] == [ColumnRole.PERIOD_AMOUNT] * 12
    assert roles(result)[14] is ColumnRole.TOTAL, "a total must never be counted as a month"
    assert result.issues == ()


def test_budget_in_the_column_names_is_enough():
    result = suggest_structure(
        dataset("Account Code", *(num(f"{month} Budget") for month in MONTHS))
    )
    assert result.kind is DatasetKind.BUDGET
    assert result.layout is TableLayout.MONTHS_ACROSS


def test_a_long_budget_needs_a_period_column():
    with_period = suggest_structure(
        dataset("Account Code", "Period", num("Budget Amount"), name="data")
    )
    assert with_period.kind is DatasetKind.BUDGET
    assert with_period.layout is TableLayout.LONG
    assert with_period.issues == ()

    annual_only = suggest_structure(dataset("Account Code", num("Annual Budget")))
    assert annual_only.kind is DatasetKind.BUDGET
    assert annual_only.columns[1].role is ColumnRole.AMOUNT
    assert "role_missing" in codes(annual_only), "EC-26 starts here: no monthly phasing"


def test_months_across_with_no_label_are_not_guessed():
    result = suggest_structure(dataset("Account Code", *(num(month) for month in MONTHS)))
    assert result.kind is DatasetKind.UNKNOWN
    assert result.confidence == 0
    assert "dataset_kind_unknown" in codes(result)
    assert result.layout is TableLayout.MONTHS_ACROSS, "the layout is still known"


def test_months_labelled_actual_are_a_weak_trial_balance():
    result = suggest_structure(
        dataset("Account Code", *(num(month) for month in MONTHS), name="Actuals 2026")
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence < PRESELECT


@pytest.mark.parametrize(
    "columns,name",
    [
        (("Account Code", num("Budget"), num("Actual")), "data"),
        (("Account Code", num("Jan Budget"), num("Jan Actual")), "data"),
        (("Account Code", num("Amount")), "Budget v Actual"),
        (("Account Code", num("Debit"), num("Credit")), "Budget"),
        (("Account Code", num("Amount")), "Budget and TB"),
    ],
)
def test_conflicting_evidence_about_kind_is_not_guessed(columns, name):
    result = suggest_structure(dataset(*columns, name=name))
    assert result.kind is DatasetKind.UNKNOWN
    assert result.confidence == 0
    assert "dataset_kind_unknown" in codes(result)


def test_forecast_and_plan_read_as_the_budget_kind():
    for word in ("Forecast", "Plan", "FCST"):
        result = suggest_structure(dataset("Account Code", "Month", num(word)))
        assert result.kind is DatasetKind.BUDGET, word


# --- File names ------------------------------------------------------------------------------


def test_the_file_name_helps_when_nothing_else_does():
    result = suggest_structure(
        dataset("Account Code", *(num(month) for month in MONTHS)),
        source_name="budget_2026.csv",
    )
    assert result.kind is DatasetKind.BUDGET
    assert result.confidence < PRESELECT, "one file name covers every sheet in the workbook"


@pytest.mark.parametrize(
    "columns,source_name",
    [
        (("Account", "Name", num("Balance"), num("Current")), "Budget 2025.xlsx"),
        ((("Date", "date_iso"), "Description", num("Amount")), "Budget 2025.xlsx"),
        (("Code", "Name", num("Balance")), "Trial balance.xlsx"),
    ],
)
def test_a_file_name_alone_never_preselects_a_kind(columns, source_name):
    assert suggest_structure(dataset(*columns), source_name=source_name).confidence < PRESELECT


def test_a_file_name_does_not_overrule_transaction_columns():
    result = suggest_structure(
        dataset("Account Code", "Journal No", "Narrative", num("Debit"), num("Credit")),
        source_name="Mar TB.xlsx",
    )
    assert result.kind is DatasetKind.GENERAL_LEDGER


def test_a_file_name_that_says_both_settles_nothing():
    result = suggest_structure(
        dataset("Account Code", *(num(month) for month in MONTHS)),
        source_name="tb and budget pack.xlsx",
    )
    assert result.kind is DatasetKind.UNKNOWN


def test_debit_and_credit_columns_outrank_a_budget_file_name():
    result = suggest_structure(
        dataset("Account Code", num("Debit"), num("Credit")), source_name="budget.xlsx"
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE


def test_a_sheet_that_says_actuals_outranks_a_file_that_says_budget():
    result = suggest_structure(
        dataset("Account Code", *(num(month) for month in MONTHS), name="Actuals"),
        source_name="budget pack.xlsx",
    )
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence < PRESELECT


def test_a_sheet_name_outranks_the_file_name():
    result = suggest_structure(
        dataset("Account Code", *(num(month) for month in MONTHS), name="Budget"),
        source_name="tb and budget pack.xlsx",
    )
    assert result.kind is DatasetKind.BUDGET


# --- Ledgers and everything else ---------------------------------------------------------------


def test_transaction_columns_mean_a_ledger_and_not_a_trial_balance():
    result = suggest_structure(
        dataset(
            "Account Code",
            ("Transaction Date", "date_iso"),
            "Journal No",
            "Narrative",
            num("Debit"),
            num("Credit"),
        )
    )
    assert result.kind is DatasetKind.GENERAL_LEDGER
    assert roles(result)[1:4] == [ColumnRole.TRANSACTION_DETAIL] * 3


def test_a_trial_balance_sheet_with_transaction_columns_is_not_guessed():
    result = suggest_structure(
        dataset("Account Code", "Reference", num("Debit"), num("Credit"), name="Trial Balance")
    )
    assert result.kind is DatasetKind.UNKNOWN


@pytest.mark.parametrize(
    "columns",
    [
        (("Date", "date_iso"), "Description", num("Debit"), num("Credit"), num("Balance")),
        (("Date", "date_iso"), "Reference", "Description", num("Debit"), num("Credit")),
        (("Transaction Date", "date_iso"), "Description", num("Money In"), num("Amount")),
        (("Transaction Date", "date_iso"), "Description", num("Amount"), num("Balance")),
    ],
)
def test_a_bank_statement_is_never_preselected(columns):
    """A description is not an account, however much it looks like an account name."""
    assert suggest_structure(dataset(*columns)).confidence < PRESELECT


@pytest.mark.parametrize(
    "columns",
    [
        (("Date", "date_iso"), "Account Code", "Account Name", num("Debit"), num("Credit")),
        ("Account", ("Date", "date_iso"), "Name", "Memo", num("Debit"), num("Credit")),
        ("N/C", "No", "Type", ("Date", "date_iso"), "Details", num("Debit"), num("Credit")),
    ],
)
def test_a_ledger_with_only_a_date_is_not_read_as_a_trial_balance(columns):
    assert suggest_structure(dataset(*columns)).kind is DatasetKind.GENERAL_LEDGER


def test_a_ledger_keeps_a_clear_account_code_beside_a_generic_account_column():
    result = suggest_structure(
        dataset(
            "Account Code",
            "Account",
            ("Date", "date_iso"),
            "Description",
            num("Debit"),
            num("Credit"),
        )
    )
    assert result.columns[0].role is ColumnRole.ACCOUNT_CODE
    assert result.columns[0].confidence >= PRESELECT
    assert result.columns[1].role is ColumnRole.UNASSIGNED
    assert "role_conflict" not in codes(result)
    assert result.confidence < PRESELECT


@pytest.mark.parametrize(
    "columns,name",
    [
        (("Account Name", num("Budget"), num("Variance"), num("Variance %")), "data"),
        (("Account Code", num("Amount"), num("Var")), "data"),
        (("Account Code", num("Budget"), num("Diff")), "data"),
        (("Account Code", num("Amount")), "Variance Report"),
    ],
)
def test_a_variance_report_is_not_a_budget_or_a_trial_balance(columns, name):
    result = suggest_structure(dataset(*columns, name=name))
    assert result.kind is DatasetKind.UNKNOWN


@pytest.mark.parametrize(
    "columns",
    [
        ("Code", ("Debit", "text"), ("Credit", "text")),
        ("Code", ("Debit", "empty"), ("Credit", "empty")),
        ("Code", num("Debit"), num("Debit"), num("Credit")),
        ("Account", num("Debit"), num("Credit")),
        ("column_1", num("Debit"), num("Credit")),
    ],
)
def test_a_kind_is_never_surer_than_the_columns_it_rests_on(columns):
    result = suggest_structure(dataset(*columns))
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert result.confidence < PRESELECT
    assert "uncertain" in result.reason


def test_a_lone_total_is_only_a_weak_amount():
    result = suggest_structure(
        dataset("Account Code", "Name", num("Current"), num("30 Days"), num("Total"))
    )
    assert result.columns[-1].role is ColumnRole.AMOUNT
    assert result.columns[-1].confidence < PRESELECT
    assert result.confidence < PRESELECT


def test_no_account_column_means_no_kind():
    result = suggest_structure(dataset("Customer", "Invoice", num("Amount")))
    assert result.kind is DatasetKind.UNKNOWN
    assert "dataset_kind_unknown" in codes(result)


def test_no_amount_column_means_no_kind():
    result = suggest_structure(dataset("Account Code", "Account Name"))
    assert result.kind is DatasetKind.UNKNOWN


def test_a_chart_of_accounts_named_budget_is_not_a_budget():
    result = suggest_structure(dataset("Account Code", "Account Name", name="Budget"))
    assert result.kind is DatasetKind.UNKNOWN


# --- Reading column names --------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "Credit Limit",
        "Credit Note",
        "Debit Note",
        "Account Type",
        "Account Group",
        "Budget Holder",
        "Budget Code",
        "Plan Code",
        "Actual Owner",
        "Phone and Internet Costs",
        "Periodicity",
        "Datestamp",
        "Mayor",
        "Marketing",
        "Q1",
        "13",
        "Period 14",
        "Month 13",
        "2026",
        "202613",
        "400001",
        "400012",
        "13/2026",
        "Department Name",
        "Region",
        "",
    ],
)
def test_names_that_only_resemble_a_role_are_left_unassigned(name):
    result = suggest_structure(dataset(num(name)))
    assert result.columns[0].role is ColumnRole.UNASSIGNED
    assert result.columns[0].confidence == 0


@pytest.mark.parametrize(
    "name,role",
    [
        ("Debit (£)", ColumnRole.DEBIT),
        ("Debit GBP", ColumnRole.DEBIT),
        ("DEBIT", ColumnRole.DEBIT),
        ("  debit  ", ColumnRole.DEBIT),
        ("Dr", ColumnRole.DEBIT),
        ("Dr Amount", ColumnRole.DEBIT),
        ("Debit Balance", ColumnRole.DEBIT),
        ("Cr", ColumnRole.CREDIT),
        ("Credit $", ColumnRole.CREDIT),
        ("Amount (USD)", ColumnRole.AMOUNT),
        ("Movement", ColumnRole.MOVEMENT),
    ],
)
def test_amount_names_are_read_through_units_and_case(name, role):
    assert suggest_structure(dataset(num(name))).columns[0].role is role


@pytest.mark.parametrize(
    "name,role",
    [
        ("Nominal Code", ColumnRole.ACCOUNT_CODE),
        ("GL Account", ColumnRole.ACCOUNT_CODE),
        ("A/C", ColumnRole.ACCOUNT_CODE),
        ("Acct No", ColumnRole.ACCOUNT_CODE),
        ("Account Name", ColumnRole.ACCOUNT_NAME),
        ("Nominal Description", ColumnRole.ACCOUNT_NAME),
        ("Department", ColumnRole.COST_CENTRE),
        ("Cost Center", ColumnRole.COST_CENTRE),
        ("Dept", ColumnRole.COST_CENTRE),
        ("Month", ColumnRole.PERIOD),
        ("Period End", ColumnRole.PERIOD),
        ("Fiscal Year", ColumnRole.YEAR),
    ],
)
def test_identity_names_are_recognised(name, role):
    assert suggest_structure(dataset(name)).columns[0].role is role


@pytest.mark.parametrize(
    "name",
    [
        "Jan",
        "january",
        "SEPT",
        "Sep",
        "Jan-26",
        "Jan 2026",
        "January 2026",
        "Jan26",
        "26-Jan",
        "2026-01",
        "2026/12",
        "01/2026",
        "1/2026",
        "202601",
        "2026-01-31",
        "2026-01-31 00:00:00",
        "31/01/2026",
        "P1",
        "P01",
        "P13",
        "Period 1",
        "Period 13",
        "M1",
        "Month 12",
        "FY26 Jan",
        "Jan Budget",
        "Budget Jan",
    ],
)
def test_month_columns_are_recognised_in_common_forms(name):
    assert suggest_structure(dataset(num(name))).columns[0].role is ColumnRole.PERIOD_AMOUNT


def test_an_empty_month_column_is_still_a_month():
    """A year-to-date export usually has empty columns for the months still to come."""
    column = suggest_structure(dataset(("Dec", "empty"))).columns[0]
    assert column.role is ColumnRole.PERIOD_AMOUNT
    assert column.confidence >= PRESELECT


# --- Values that do not fit the name -----------------------------------------------------------


@pytest.mark.parametrize(
    "name,kind",
    [
        ("Debit", "text"),
        ("Amount", "date_iso"),
        ("Jan", "text"),
        ("Total", "text"),
        ("Account Name", "number"),
        ("Account Code", "date_iso"),
        ("Debit", "empty"),
    ],
)
def test_a_name_the_values_do_not_support_is_only_weak(name, kind):
    column = suggest_structure(dataset((name, kind))).columns[0]
    assert column.role is not ColumnRole.UNASSIGNED
    assert column.confidence < PRESELECT


@pytest.mark.parametrize("kind", ["number", "number_ambiguous", "number_comma_decimal"])
def test_every_numeric_type_fits_an_amount(kind):
    assert suggest_structure(dataset(("Debit", kind))).columns[0].confidence >= PRESELECT


def test_a_code_can_be_text_because_leading_zeros_matter():
    assert suggest_structure(dataset("Account Code")).columns[0].confidence >= PRESELECT
    assert suggest_structure(dataset(num("Account Code"))).columns[0].confidence >= PRESELECT


# --- Two columns wanting one role --------------------------------------------------------------


def test_two_columns_for_one_role_are_both_weak_and_reported():
    result = suggest_structure(dataset("Account Code", num("Amount"), num("Value")))
    assert result.columns[1].confidence < PRESELECT
    assert result.columns[2].confidence < PRESELECT
    conflicts = [issue for issue in result.issues if issue.code == "role_conflict"]
    assert [issue.location for issue in conflicts] == ["column 2", "column 3"]
    assert all(issue.severity is Severity.WARN for issue in conflicts)


def test_month_and_transaction_columns_do_not_conflict_with_themselves():
    result = suggest_structure(dataset(num("Jan"), num("Feb"), "Reference", "Journal No"))
    assert "role_conflict" not in codes(result)


# --- Amount basis (AR-22) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "columns,basis",
    [
        ((num("Debit"), num("Credit")), AmountBasis.UNKNOWN),
        ((num("YTD Debit"), num("YTD Credit")), AmountBasis.YTD_CUMULATIVE),
        ((num("Cumulative Amount"),), AmountBasis.YTD_CUMULATIVE),
        ((num("Year to Date Amount"),), AmountBasis.YTD_CUMULATIVE),
        ((num("YTD"),), AmountBasis.YTD_CUMULATIVE),
        ((num("Closing Balance"),), AmountBasis.YTD_CUMULATIVE),
        ((num("Movement"),), AmountBasis.PERIODIC),
        ((num("Period Debit"), num("Period Credit")), AmountBasis.PERIODIC),
        ((num("MTD Amount"),), AmountBasis.PERIODIC),
        ((num("Debit"), num("Credit"), num("YTD Debit"), num("YTD Credit")), AmountBasis.MIXED),
        ((num("Movement"), num("Closing Balance")), AmountBasis.MIXED),
        ((num("Jan"), num("Feb")), AmountBasis.UNKNOWN),
        ((num("YTD Movement"),), AmountBasis.YTD_CUMULATIVE),
        ((num("Closing Balance MTD"),), AmountBasis.PERIODIC),
        ((num("PTD Debit"), num("PTD Credit")), AmountBasis.PERIODIC),
        ((num("PTD Debit"), num("YTD Debit")), AmountBasis.MIXED),
        ((num("YTD MTD Amount"),), AmountBasis.MIXED),
    ],
)
def test_the_amount_basis_is_read_only_from_explicit_evidence(columns, basis):
    assert suggest_structure(dataset("Account Code", *columns)).amount_basis is basis


def test_an_opening_balance_or_total_does_not_affect_the_basis():
    result = suggest_structure(
        dataset("Account Code", num("Opening Balance"), num("Movement"), num("Total"))
    )
    assert result.amount_basis is AmountBasis.PERIODIC


# --- What every suggestion must guarantee ------------------------------------------------------


PERSON = "Jane Doe 07700 900123"


@pytest.mark.parametrize(
    "columns",
    [
        ((PERSON, "text"), num("Debit")),
        (num(f"Debit {PERSON}"), num("Amount"), num("Value")),
        (num(PERSON),),
    ],
)
def test_reasons_and_findings_never_repeat_file_content(columns):
    result = suggest_structure(dataset(*columns, name=PERSON), source_name=f"{PERSON}.csv")
    text = " ".join(
        [result.reason]
        + [column.reason for column in result.columns]
        + [issue.message for issue in result.issues]
        + [issue.location or "" for issue in result.issues]
    )
    assert "Jane" not in text
    assert "07700" not in text


def test_a_position_in_a_finding_is_counted_from_one():
    result = suggest_structure(dataset("Account Code", num("Amount"), num("Value")))
    assert {issue.location for issue in result.issues} == {"column 2", "column 3"}


NAMES = st.one_of(
    st.text(max_size=30),
    st.sampled_from(
        (
            "Debit",
            "Credit",
            "Amount",
            "Account",
            "Account Code",
            "Name",
            "Budget",
            "Actual",
            "Jan",
            "YTD",
            "Total",
            "Period",
            "Reference",
        )
    ),
)
COLUMNS = st.lists(st.tuples(NAMES, st.sampled_from(TYPES)), max_size=12)


@given(COLUMNS, NAMES)
def test_every_column_gets_one_suggestion_and_rules_never_reach_auto_accept(columns, sheet):
    profile = dataset(*columns, name=sheet)
    result = suggest_structure(profile)

    assert [column.position for column in result.columns] == list(range(len(columns)))
    assert 0 <= result.confidence < AUTO_ACCEPT_CONFIDENCE
    for column in result.columns:
        assert 0 <= column.confidence < AUTO_ACCEPT_CONFIDENCE
        assert column.reason
        assert (column.confidence == 0) == (column.role is ColumnRole.UNASSIGNED)
    assert (result.confidence == 0) == (result.kind is DatasetKind.UNKNOWN)
    assert ("dataset_kind_unknown" in codes(result)) == (result.kind is DatasetKind.UNKNOWN)
    assert all(issue.severity is Severity.WARN for issue in result.issues)
    assert result == suggest_structure(profile), "the same input gives the same answer"


# --- From a real file through the adapters ---------------------------------------------------


def discover(path: Path) -> tuple[DatasetProfile, ...]:
    cfg = FileSourceProfile(path)
    return adapter_for(cfg).discover(cfg).datasets


def test_a_csv_trial_balance_end_to_end(tmp_path):
    path = tmp_path / "export.csv"
    path.write_text(
        "Trial Balance,,,\nN/C,Name,Debit,Credit\n0400,Sales,,1200.50\n7000,Rent,1200.50,\n",
        encoding="utf-8",
    )
    result = suggest_structure(discover(path)[0], source_name=path.name)
    assert result.kind is DatasetKind.TRIAL_BALANCE
    assert roles(result) == [
        ColumnRole.ACCOUNT_CODE,
        ColumnRole.ACCOUNT_NAME,
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
    ]


def test_a_workbook_budget_end_to_end_with_real_date_headers(tmp_path):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Budget FY26"
    months = [datetime(2026, month, 1) for month in range(1, 13)]
    sheet.append(["Account Code", "Cost Centre", *months, "Total"])
    sheet.append(["4000", "SALES", *([100] * 12), 1200])
    sheet.append(["7000", "ADMIN", *([50] * 12), 600])
    path = tmp_path / "plan.xlsx"
    workbook.save(path)

    result = suggest_structure(discover(path)[0], source_name=path.name)
    assert result.kind is DatasetKind.BUDGET
    assert result.layout is TableLayout.MONTHS_ACROSS
    assert roles(result).count(ColumnRole.PERIOD_AMOUNT) == 12
    assert roles(result)[-1] is ColumnRole.TOTAL
