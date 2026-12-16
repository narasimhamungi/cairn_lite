"""Reviewer decisions and the accounts a run maps."""

import pytest
from analysis_support import BUDGET_ROWS, RUN_TOML, TB_ROWS, TRUTH, make_dataset, write_csv

from cairn_core.analysis.config import load_config
from cairn_core.analysis.inputs import load_file
from cairn_core.analysis.review import (
    ReviewError,
    load_decisions,
    load_rules,
    mapping_lines,
    review_accounts,
)
from cairn_core.mapping.chart import load_standard_chart
from cairn_core.mapping.suggest import Band, Layer
from cairn_core.mapping.template import load_uk_sme_template

CHART = load_standard_chart()
TEMPLATE = load_uk_sme_template(CHART)
ODD_ROWS = [
    *TB_ROWS,
    ("2026-01", "ABC1", "Zzq", "10", ""),
    ("2026-01", "3000", "Share capital", "", "10"),
]


def review(folder):
    config = load_config(folder)
    actuals = [load_file(spec) for spec in config.actuals]
    accounts, found = review_accounts(
        actuals, config, CHART, TEMPLATE, [load_file(spec) for spec in config.budgets]
    )
    return {account.account_code: account for account in accounts}, found


def test_a_listed_account_takes_the_reviewers_line(tmp_path):
    accounts, found = review(make_dataset(tmp_path, decisions={"4000": "PL.REV.SERVICES"}))
    assert (accounts["4000"].final_line, accounts["4000"].source) == ("PL.REV.SERVICES", "reviewer")
    assert found == ()


def test_an_unlisted_batch_confirm_suggestion_is_accepted(tmp_path):
    accounts, _ = review(make_dataset(tmp_path, decisions={}))
    rent = accounts["7100"]
    assert rent.suggestion.band is Band.BATCH_CONFIRM
    assert (rent.final_line, rent.source) == ("PL.PREMISES.RENT", "accepted")


def test_an_unlisted_suggestion_someone_must_pick_stays_unmapped(tmp_path):
    accounts, _ = review(make_dataset(tmp_path, tb_rows=ODD_ROWS, decisions={}))
    odd = accounts["ABC1"]
    assert odd.suggestion.band in {Band.USER_PICKS, Band.UNMAPPED}
    assert (odd.final_line, odd.source) == (None, "none")
    assert "ABC1" not in {line.account_code for line in mapping_lines(tuple(accounts.values()))}


def test_an_unlisted_material_suggestion_needs_explicit_confirmation(tmp_path):
    toml = RUN_TOML.replace('mapping_amount = "100000"', 'mapping_amount = "100"')
    accounts, _ = review(make_dataset(tmp_path, decisions={}, toml=toml))
    sales = accounts["4000"]
    assert sales.suggestion.band is Band.EXPLICIT_CONFIRM
    assert sales.final_line is None


def test_a_decision_for_an_account_not_in_the_data_is_a_warning(tmp_path):
    _, found = review(make_dataset(tmp_path, decisions={**TRUTH, "9999": "PL.ADMIN.OFFICE"}))
    (item,) = found
    assert (item.code, item.blocks, item.account_code) == (
        "decision_unknown_account",
        False,
        "9999",
    )


def test_two_decisions_for_one_account_block(tmp_path):
    folder = make_dataset(tmp_path)
    with (folder / "decisions.csv").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("main,4000,PL.REV.SERVICES\n")
    _, found = review(folder)
    assert [(item.code, item.blocks) for item in found] == [("decision_duplicate", True)]


def test_a_decision_to_a_total_line_is_kept_for_validation_to_block(tmp_path):
    accounts, _ = review(make_dataset(tmp_path, decisions={**TRUTH, "4000": "PL.REV"}))
    assert accounts["4000"].final_line == "PL.REV"


def test_a_budget_only_account_is_reviewed(tmp_path):
    extra = [(month, "4100", "Consultancy income", "-100") for month in ("2026-01", "2026-02")]
    accounts, _ = review(make_dataset(tmp_path, budget_rows=[*BUDGET_ROWS, *extra]))
    assert accounts["4100"].final_line is not None


def test_a_prior_mapping_is_reused_and_auto_accepted(tmp_path):
    toml = RUN_TOML.replace(
        'approved_by = "B Reviewer"', 'approved_by = "B Reviewer"\nprior = "prior.csv"'
    )
    folder = tmp_path / "set"
    folder.mkdir()
    write_csv(
        folder / "prior.csv",
        ("ledger", "account_code", "account_name", "line_code"),
        [("main", "4000", "Sales", "PL.REV.SERVICES")],
    )
    make_dataset(folder, decisions={}, toml=toml)
    accounts, _ = review(folder)
    sales = accounts["4000"].suggestion
    assert (sales.layer, sales.band) == (Layer.EXACT_REUSE, Band.AUTO_ACCEPT)
    assert accounts["4000"].final_line == "PL.REV.SERVICES"


def test_company_rules_are_read(tmp_path):
    path = write_csv(
        tmp_path / "rules.csv",
        ("line_code", "low", "high", "phrase"),
        [("PL.ADMIN.OFFICE", "7500", "7599", ""), ("PL.REV.SERVICES", "", "", "consultancy")],
    )
    first, second = load_rules(path)
    assert (first.low, first.high, first.phrase) == ("7500", "7599", None)
    assert (second.low, second.phrase) == (None, "consultancy")


@pytest.mark.parametrize(
    "text",
    ["ledger,code,line\nmain,1,PL.X\n", "ledger,account_code,line_code\nmain,,PL.X\n"],
)
def test_a_bad_decisions_file_is_refused(tmp_path, text):
    path = tmp_path / "decisions.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ReviewError):
        load_decisions(path)


TYPED_TOML = RUN_TOML.replace(
    'entity = "T1"\n\n[budget]',
    'entity = "T1"\n[actuals.columns]\naccount_type = "Type"\naccount_group = "Group"\n\n[budget]',
)
TYPES = {
    "1200": ("Current Assets", "Bank"),
    "3000": ("Equity", ""),
    "4000": ("Revenue", "Sales"),
    "5000": ("Expenses", "Cost of sales"),
    "7000": ("Expenses", "Staff"),
    "7100": ("Expenses", "Premises"),
}


def typed_dataset(folder, decisions=None, types=TYPES, extra=()):
    make_dataset(folder, decisions=decisions, toml=TYPED_TOML)
    rows = [(*row, *types[row[1]]) for row in TB_ROWS] + list(extra)
    header = ("Period", "Nominal Code", "Account Name", "Debit", "Credit", "Type", "Group")
    write_csv(folder / "tb.csv", header, rows)
    return folder


def test_the_type_and_group_columns_reach_the_suggestion(tmp_path):
    extra = [("2026-01", "ABC1", "Equipment", "10", "", "Profit and Loss", "Depreciation")]
    accounts, found = review(typed_dataset(tmp_path, extra=extra))
    assert accounts["ABC1"].suggestion.line_code == "PL.DA.DEPRECIATION"
    assert found == ()


def test_a_final_line_the_account_type_rules_out_is_a_warning(tmp_path):
    decisions = {**TRUTH, "7000": "BS.CL.ACCRUALS"}
    _, found = review(typed_dataset(tmp_path, decisions=decisions))
    assert [(f.code, f.account_code, f.blocks) for f in found] == [
        ("line_against_type", "7000", False)
    ]


def test_an_account_type_cairn_cannot_read_is_noted_once_per_ledger(tmp_path):
    types = {**TYPES, "7000": ("Payroll", ""), "7100": ("Premises", "")}
    _, found = review(typed_dataset(tmp_path, types=types))
    assert [(f.code, f.ledger, f.account_code, f.blocks) for f in found] == [
        ("type_unread", "main", None, False)
    ]
