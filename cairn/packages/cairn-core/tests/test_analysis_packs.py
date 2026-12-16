"""Validation packs: the checks a run must pass before its figures are shown."""

import pytest
from analysis_support import BUDGET_ROWS, RUN_TOML, TB_ROWS, TRUTH, make_dataset

from cairn_core.analysis.config import load_config
from cairn_core.analysis.inputs import load_file
from cairn_core.analysis.packs import PackCheck, run_packs
from cairn_core.analysis.review import mapping_lines, review_accounts
from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.template import load_uk_sme_template

CHART = load_standard_chart()
TEMPLATE = load_uk_sme_template(CHART)
CONTROLS = 'entity = "T1"\n{}\n[budget]'


def packs(folder):
    config = load_config(folder)
    actuals = [load_file(spec) for spec in config.actuals]
    budgets = [load_file(spec) for spec in config.budgets]
    accounts, extra = review_accounts(actuals, config, CHART, TEMPLATE, budgets)
    return run_packs(config, actuals, budgets, mapping_lines(accounts), CHART, extra)


def blocking(report):
    return {(item.check, item.code) for item in report.findings if item.blocks}


def warnings(report):
    return {(item.check, item.code) for item in report.findings if not item.blocks}


def with_controls(text):
    return RUN_TOML.replace('entity = "T1"\n\n[budget]', CONTROLS.format(text), 1)


def test_a_clean_input_has_no_findings(tmp_path):
    report = packs(
        make_dataset(tmp_path, toml=with_controls('control_rows = 12\ncontrol_debits = "21000"\n'))
    )
    assert report.findings == ()
    assert not report.blocks


@pytest.mark.parametrize(
    ("controls", "code"),
    [
        ("control_rows = 11\n", "control_rows_mismatch"),
        ('control_debits = "20999.99"\n', "control_debits_mismatch"),
    ],
)
def test_a_control_total_that_disagrees_blocks(tmp_path, controls, code):
    report = packs(make_dataset(tmp_path, toml=with_controls(controls)))
    assert blocking(report) == {(PackCheck.CONTROL_TOTAL, code)}
    (item,) = report.findings
    assert item.amount is not None and item.amount != 0


def test_a_month_missing_from_the_actuals_blocks(tmp_path):
    rows = [row for row in TB_ROWS if row[0] != "2026-02"]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert blocking(report) == {(PackCheck.PERIOD_COVERAGE, "missing_month")}
    assert report.findings[0].period == "2026-02"


def test_a_month_missing_from_the_budget_blocks(tmp_path):
    rows = [row for row in BUDGET_ROWS if row[0] != "2026-01"]
    report = packs(make_dataset(tmp_path, budget_rows=rows))
    assert blocking(report) == {(PackCheck.PERIOD_COVERAGE, "missing_month")}


def test_a_period_outside_the_financial_year_blocks(tmp_path):
    rows = [
        *TB_ROWS,
        ("2027-03", "1200", "Bank current account", "5", ""),
        ("2027-03", "4000", "Sales", "", "5"),
    ]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert blocking(report) == {(PackCheck.PERIOD_COVERAGE, "period_outside_year")}


def test_rows_after_the_reporting_month_are_left_out_with_a_warning(tmp_path):
    rows = [
        *TB_ROWS,
        ("2026-03", "1200", "Bank current account", "5", ""),
        ("2026-03", "4000", "Sales", "", "7"),
    ]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert not report.blocks
    assert warnings(report) == {(PackCheck.PERIOD_COVERAGE, "after_reporting")}


def test_an_unbalanced_month_blocks(tmp_path):
    rows = [(*row[:3], "2100", "") if row[:2] == ("2026-02", "1200") else row for row in TB_ROWS]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert blocking(report) == {(PackCheck.ACCOUNTING_IDENTITY, "tb_unbalanced")}
    (item,) = report.findings
    assert (item.period, str(item.amount)) == ("2026-02", "100")


def test_a_duplicate_row_blocks(tmp_path):
    rows = [*TB_ROWS, TB_ROWS[-1]]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert (PackCheck.ACCOUNTING_IDENTITY, "duplicate_row") in blocking(report)


def test_unmapped_activity_blocks(tmp_path):
    rows = [
        *TB_ROWS,
        ("2026-01", "ABC1", "Zzq", "10", ""),
        ("2026-01", "3000", "Share capital", "", "10"),
    ]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert blocking(report) == {(PackCheck.MAPPING_COMPLETENESS, "unmapped_activity")}
    assert report.findings[0].account_code == "ABC1"


def test_a_decision_to_a_total_line_blocks(tmp_path):
    report = packs(make_dataset(tmp_path, decisions={**TRUTH, "4000": "PL.REV"}))
    assert blocking(report) == {(PackCheck.MAPPING_COMPLETENESS, "not_postable")}


def test_a_budgeted_account_that_is_not_mapped_blocks(tmp_path):
    rows = [*BUDGET_ROWS, ("2026-01", "ABC2", "Zzq", "100")]
    report = packs(make_dataset(tmp_path, budget_rows=rows))
    assert blocking(report) == {(PackCheck.PLAN_ALIGNMENT, "budget_unmapped")}


def test_a_budget_on_a_balance_sheet_line_is_a_warning(tmp_path):
    rows = [*BUDGET_ROWS, ("2026-01", "1200", "Bank current account", "100")]
    report = packs(make_dataset(tmp_path, budget_rows=rows))
    assert not report.blocks
    assert warnings(report) == {(PackCheck.PLAN_ALIGNMENT, "budget_on_balance_sheet")}


def test_an_account_against_its_lines_sign_is_a_warning(tmp_path):
    report = packs(make_dataset(tmp_path, decisions={**TRUTH, "4000": "PL.COGS.MATERIALS"}))
    assert not report.blocks
    assert (PackCheck.MAPPING_COMPLETENESS, "natural_sign") in warnings(report)


@pytest.mark.parametrize("approver", ["A Preparer", "a  preparer", " A PREPARER "])
def test_the_preparer_cannot_approve(tmp_path, approver):
    toml = RUN_TOML.replace('approved_by = "B Reviewer"', f'approved_by = "{approver}"')
    report = packs(make_dataset(tmp_path, toml=toml))
    assert blocking(report) == {(PackCheck.FOUR_EYES, "same_person")}


def test_a_file_problem_is_reported_by_the_file_read_check(tmp_path):
    rows = [*TB_ROWS, ("Q1", "4000", "Sales", "", "5")]
    report = packs(make_dataset(tmp_path, tb_rows=rows))
    assert (PackCheck.FILE_READ, "bad_period") in blocking(report)
    item = report.for_check(PackCheck.FILE_READ)[0]
    assert (item.row, item.column) == (14, "Period")


QUARTERLY = RUN_TOML.replace(
    'first = "2026-01"\nreporting = "2026-02"',
    'first = "2025-12"\nreporting = "2026-03"\nevery = 3',
)


def quarterly_rows(rows):
    moved = {"2026-01": "2025-12", "2026-02": "2026-03"}
    return [(moved.get(row[0], row[0]), *row[1:]) for row in rows]


def test_a_quarterly_run_with_rows_only_at_quarter_ends_is_clean(tmp_path):
    folder = make_dataset(
        tmp_path,
        tb_rows=quarterly_rows(TB_ROWS),
        budget_rows=quarterly_rows(BUDGET_ROWS),
        toml=QUARTERLY,
    )
    report = packs(folder)
    assert not report.blocks
    assert warnings(report) == set()


def test_a_row_between_quarter_ends_blocks_instead_of_being_dropped(tmp_path):
    rows = [
        *quarterly_rows(TB_ROWS),
        ("2026-02", "1200", "Bank current account", "5", ""),
        ("2026-02", "4000", "Sales", "", "5"),
    ]
    folder = make_dataset(
        tmp_path, tb_rows=rows, budget_rows=quarterly_rows(BUDGET_ROWS), toml=QUARTERLY
    )
    report = packs(folder)
    assert (PackCheck.PERIOD_COVERAGE, "between_periods") in blocking(report)
    assert (PackCheck.PERIOD_COVERAGE, "after_reporting") not in warnings(report)
    (found,) = [item for item in report.findings if item.code == "between_periods"]
    assert found.period == "2026-02"
