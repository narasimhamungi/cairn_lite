"""Balance controls, the budget lock, management adjustments and management figures."""

import json
from decimal import Decimal
from hashlib import sha256

import pytest
from analysis_support import RUN_TOML, make_dataset, write_csv
from openpyxl import load_workbook

from cairn_core.analysis.config import ConfigError, load_config
from cairn_core.analysis.outputs import MAPPING_CSV, results_json, write_outputs
from cairn_core.analysis.pdf import PACK_PDF, render_pdf
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.render import PACK_XLSX, render_html
from cairn_core.analysis.review import load_prior
from cairn_core.analysis.tables import from_spreadsheet_safe, spreadsheet_safe
from cairn_core.cli import main

CLOSING = [
    ("main", "1200", "13500"),
    ("main", "3000", "-10000"),
    ("main", "4000", "-11000"),
    ("main", "5000", "4500"),
    ("main", "7000", "2000"),
    ("main", "7100", "1000"),
]
ADJUSTMENT_HEADER = (
    "line_code", "period", "amount", "reason", "evidence", "prepared_by", "approved_by",
)  # fmt: skip
ACCRUAL = [
    ("PL.PREMISES.RENT", "2026-02", "200", "Rent not yet invoiced", "Lease s4", "A P", "B R"),
    ("BS.CL.ACCRUALS", "2026-02", "-200", "Rent not yet invoiced", "Lease s4", "A P", "B R"),
]


def with_review(**keys):
    lines = "".join(f'\n{key} = "{value}"' for key, value in keys.items())
    return RUN_TOML.replace('approved_by = "B Reviewer"', f'approved_by = "B Reviewer"{lines}')


def locked(digest):
    budget = '[budget]\nfile = "budget.csv"'
    return RUN_TOML.replace(budget, f'{budget}\nlocked_sha256 = "{digest}"')


def blocking(result):
    return [(item.code, item.account_code or item.line_code, item.amount)
            for item in result.packs.findings if item.blocks]  # fmt: skip


def codes(result):
    return [item.code for item in result.packs.findings]


# The closing roll-forward


def test_closing_balances_that_agree_add_no_finding(tmp_path):
    folder = make_dataset(tmp_path, toml=with_review(closing="closing.csv"))
    write_csv(folder / "closing.csv", ("ledger", "account_code", "balance"), CLOSING)
    result = run_folder(folder)
    assert result.approved and codes(result) == []


def test_a_closing_balance_that_differs_blocks_with_the_difference(tmp_path):
    folder = make_dataset(tmp_path, toml=with_review(closing="closing.csv"))
    rows = [(*row[:2], "13400") if row[1] == "1200" else row for row in CLOSING]
    write_csv(folder / "closing.csv", ("ledger", "account_code", "balance"), rows)
    result = run_folder(folder)
    assert blocking(result) == [("rollforward_mismatch", "1200", Decimal(100))]
    assert result.statements is None


def test_an_account_only_in_the_closing_file_blocks(tmp_path):
    folder = make_dataset(tmp_path, toml=with_review(closing="closing.csv"))
    rows = [*CLOSING, ("main", "2100", "-50")]
    write_csv(folder / "closing.csv", ("ledger", "account_code", "balance"), rows)
    assert blocking(run_folder(folder)) == [("rollforward_mismatch", "2100", Decimal(50))]


def test_a_closing_amount_that_is_not_a_number_stops_the_run(tmp_path):
    from cairn_core.analysis.review import ReviewError

    folder = make_dataset(tmp_path, toml=with_review(closing="closing.csv"))
    write_csv(folder / "closing.csv", ("ledger", "account_code", "balance"), [("main", "1", "x")])
    with pytest.raises(ReviewError, match="row 2 balance is not an amount"):
        run_folder(folder)


# The budget lock


def test_a_budget_that_matches_its_lock_runs(tmp_path):
    folder = make_dataset(tmp_path / "first")
    digest = sha256((folder / "budget.csv").read_bytes()).hexdigest()
    folder = make_dataset(tmp_path / "second", toml=locked(digest))
    result = run_folder(folder)
    assert result.approved
    files = json.loads(results_json(result))["files"]
    assert [item["locked"] for item in files] == [False, True]


def test_a_budget_changed_after_its_lock_blocks(tmp_path):
    result = run_folder(make_dataset(tmp_path, toml=locked("0" * 64)))
    assert [(item.code, item.ledger) for item in result.packs.findings if item.blocks] == [
        ("budget_changed", "main")
    ]


def test_a_lock_that_is_not_a_sha256_is_refused(tmp_path):
    with pytest.raises(ConfigError, match="locked_sha256"):
        load_config(make_dataset(tmp_path, toml=locked("abc")))


def test_the_lock_command_prints_the_line_to_add(tmp_path, capsys):
    folder = make_dataset(tmp_path)
    digest = sha256((folder / "budget.csv").read_bytes()).hexdigest()
    assert main(["lock", str(folder)]) == 0
    assert capsys.readouterr().out == f'budget.csv (not locked): locked_sha256 = "{digest}"\n'


# Management adjustments


def adjusted(tmp_path, rows):
    folder = make_dataset(tmp_path, toml=with_review(adjustments="adjustments.csv"))
    write_csv(folder / "adjustments.csv", ADJUSTMENT_HEADER, rows)
    return run_folder(folder)


def test_an_approved_accrual_changes_the_reported_figures(tmp_path):
    result = adjusted(tmp_path, ACCRUAL)
    assert result.approved and result.statements is not None
    assert result.statements.actual_ytd["PL.PREMISES.RENT"] == Decimal(1200)
    assert result.statements.balance_sheet["BS.CL.ACCRUALS"] == Decimal(-200)
    assert result.adjustment_effect() == {
        "BS.CL.ACCRUALS": Decimal(-200),
        "PL.PREMISES.RENT": Decimal(200),
    }


def test_the_pack_reconciles_the_ledger_to_the_reported_figures(tmp_path):
    result = adjusted(tmp_path, ACCRUAL)
    html = render_html(result)
    assert "<h2>Management adjustments</h2>" in html and "Rent not yet invoiced" in html
    document = json.loads(results_json(result))
    effect = document["adjustments"]["effect"]
    assert effect == {"BS.CL.ACCRUALS": "-200", "PL.PREMISES.RENT": "200"}
    assert "Rent not yet invoiced" not in results_json(result).decode("utf-8")
    write_outputs(result, tmp_path / "out")
    sheet = load_workbook(tmp_path / "out" / PACK_XLSX)["Adjustments"]
    rows = [[cell.value for cell in row] for row in sheet.iter_rows(min_row=2)]
    assert ["PL.PREMISES.RENT", "Rent", 1000, 200, 1200] in rows
    assert ["BS.CL.ACCRUALS", "Accruals", 0, 200, 200] in rows


def test_an_adjustment_must_balance_name_a_line_and_have_another_approver(tmp_path):
    rows = [
        ("PL.PREMISES.RENT", "2026-02", "200", "r", "e", "A P", " a  p "),
        ("PL.NOT_A_LINE", "2026-01", "0", "r", "e", "A P", "B R"),
        ("PL.TOTAL", "2026-05", "0", "r", "e", "A P", "B R"),
    ]
    result = adjusted(tmp_path, rows)
    found = [(item.code, item.row, item.period) for item in result.packs.findings if item.blocks]
    assert found == [
        ("adjustment_same_person", 2, "2026-02"),
        ("adjustment_bad_line", 3, "2026-01"),
        ("adjustment_bad_line", 4, None),
        ("adjustment_bad_period", 4, None),
        ("adjustment_unbalanced", None, "2026-02"),
    ]
    assert not result.approved


def test_text_in_the_wrong_column_never_reaches_the_results(tmp_path):
    rows = [("Rent for Jo Bloggs", "Jo's flat", "0", "r", "e", "A P", "B R")]
    result = adjusted(tmp_path, rows)
    found = [(i.code, i.row, i.line_code, i.period) for i in result.packs.findings if i.blocks]
    assert found == [
        ("adjustment_bad_line", 2, None, None),
        ("adjustment_bad_period", 2, None, None),
    ]
    assert "Bloggs" not in results_json(result).decode("utf-8")


# Management figures


def against(tmp_path, rows, tolerance=None):
    toml = with_review(management="management.csv")
    if tolerance is not None:
        limit = 'mapping_amount = "100000"'
        toml = toml.replace(limit, f'{limit}\nmanagement_tolerance = "{tolerance}"')
    folder = make_dataset(tmp_path, toml=toml)
    write_csv(folder / "management.csv", ("line_code", "period", "amount"), rows)
    return run_folder(folder)


def test_management_figures_that_agree_are_quiet(tmp_path):
    rows = [
        ("PL.REV.GOODS", "ytd", "11000"),
        ("PL.REV.GOODS", "2026-01", "5000"),
        ("PL.PROFIT", "YTD", "3500"),
        ("BS.CA.BANK", "2026-02", "13500"),
    ]
    result = against(tmp_path, rows)
    assert result.approved and codes(result) == []


def test_a_management_figure_that_differs_blocks(tmp_path):
    result = against(
        tmp_path, [("PL.REV.GOODS", "YTD", "10900"), ("BS.CA.BANK", "2026-02", "13600")]
    )
    assert blocking(result) == [
        ("management_pl_mismatch", "PL.REV.GOODS", Decimal(100)),
        ("management_bs_mismatch", "BS.CA.BANK", Decimal(-100)),
    ]
    assert result.statements is None


def test_a_difference_within_the_tolerance_is_accepted(tmp_path):
    assert against(tmp_path, [("PL.REV.GOODS", "YTD", "10999.50")], tolerance="1").approved


def test_a_management_figure_the_pack_cannot_show_blocks(tmp_path):
    rows = [
        ("PL.NOPE", "YTD", "1"),
        ("BS.CA.BANK", "2026-01", "1"),
        ("PL.REV.GOODS", "2025-12", "1"),
    ]
    found = [(item.code, item.row) for item in against(tmp_path, rows).packs.findings]
    assert found == [
        ("management_bad_row", 2),
        ("management_bad_row", 3),
        ("management_bad_row", 4),
    ]


# The PDF and the mapping file


def test_the_pdf_is_deterministic_and_is_only_written_when_approved(tmp_path):
    result = adjusted(tmp_path / "a", ACCRUAL)
    first = render_pdf(result)
    assert first.startswith(b"%PDF") and first == render_pdf(result)
    out = tmp_path / "out"
    write_outputs(result, out)
    assert (out / PACK_PDF).is_file() and (out / MAPPING_CSV).is_file()
    toml = RUN_TOML.replace('approved_by = "B Reviewer"', 'approved_by = "A Preparer"')
    blocked = run_folder(make_dataset(tmp_path / "b", toml=toml))
    assert render_pdf(blocked).startswith(b"%PDF")
    write_outputs(blocked, out)
    assert not (out / PACK_PDF).exists() and not (out / MAPPING_CSV).exists()


def test_a_name_outside_latin_1_does_not_stop_the_pdf(tmp_path):
    from analysis_support import TB_ROWS

    rows = [(r[0], r[1], "Café rent €", *r[3:]) if r[1] == "7100" else r for r in TB_ROWS]
    assert render_pdf(run_folder(make_dataset(tmp_path, tb_rows=rows))).startswith(b"%PDF")


def test_the_mapping_file_reads_back_as_next_periods_prior(tmp_path):
    from analysis_support import TB_ROWS

    rows = [(r[0], r[1], "=1+1", *r[3:]) if r[1] == "7100" else r for r in TB_ROWS]
    out = tmp_path / "out"
    write_outputs(run_folder(make_dataset(tmp_path / "set", tb_rows=rows)), out)
    text = (out / MAPPING_CSV).read_text(encoding="utf-8")
    assert "main,7100,'=1+1,PL.PREMISES.RENT" in text
    prior = {item.code: item for item in load_prior(out / MAPPING_CSV)["main"]}
    assert prior["7100"].name == "=1+1"
    assert prior["7100"].line_code == "PL.PREMISES.RENT"
    assert len(prior) == 6


def test_a_ledger_or_code_that_looks_like_a_formula_is_guarded_too(tmp_path):
    path = tmp_path / "mapping.csv"
    write_csv(
        path,
        ("ledger", "account_code", "account_name", "line_code"),
        [(spreadsheet_safe("=main"), spreadsheet_safe("-100"), "Rent", "PL.PREMISES.RENT")],
    )
    assert "'=main,'-100," in path.read_text(encoding="utf-8")
    [item] = load_prior(path)["=main"]
    assert item.code == "-100"


@pytest.mark.parametrize("text", ["=SUM(A1)", "+1", "-1", "@x", "\tx", "'=already", "plain", ""])
def test_spreadsheet_safe_text_round_trips(text):
    assert from_spreadsheet_safe(spreadsheet_safe(text)) == text
    assert not spreadsheet_safe(text).startswith(("=", "+", "-", "@", "\t"))
