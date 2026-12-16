"""A whole run, its outputs and how they are rendered."""

import json
from decimal import Decimal

from analysis_support import BUDGET_ROWS, RUN_TOML, TB_ROWS, make_dataset
from openpyxl import load_workbook

from cairn_core.analysis.outputs import MAPPING_CSV, write_outputs
from cairn_core.analysis.pdf import PACK_PDF
from cairn_core.analysis.pipeline import results_document, run_folder
from cairn_core.analysis.render import (
    PACK_HTML,
    PACK_XLSX,
    RESULTS,
    render_html,
    xlsx_hash,
)


def renamed(code, name):
    return [(row[0], row[1], name, *row[3:]) if row[1] == code else row for row in TB_ROWS]


def test_an_approved_run_has_figures_and_commentary(tmp_path):
    result = run_folder(make_dataset(tmp_path))
    assert result.approved
    assert result.statements is not None
    assert result.statements.actual_ytd["PL.PROFIT"] == Decimal(-3500)
    assert result.ytd_commentary[0].startswith("The period shows a profit of £3,500")
    assert result.month_commentary[0].startswith("The period shows a profit of £2,000")


def test_a_blocked_run_has_findings_and_no_figures(tmp_path):
    toml = RUN_TOML.replace('approved_by = "B Reviewer"', 'approved_by = "A Preparer"')
    result = run_folder(make_dataset(tmp_path, toml=toml))
    assert not result.approved
    assert result.statements is None and result.ytd_commentary == ()
    document = results_document(result)
    assert document["statements"] is None
    assert [item["code"] for item in document["findings"]] == ["same_person"]  # type: ignore[index]
    html = render_html(result)
    assert "Blocked" in html and "Profit and loss" not in html


def test_the_results_document_is_plain_data_without_account_names(tmp_path):
    folder = make_dataset(tmp_path, tb_rows=renamed("7100", "Office rent Acme"))
    text = json.dumps(results_document(run_folder(folder)))
    assert "Acme" not in text
    assert json.loads(text)["statements"]["year_to_date"]["PL.PROFIT"]["actual"] == "-3500"


def test_an_account_name_with_markup_is_escaped_in_the_html(tmp_path):
    folder = make_dataset(tmp_path, tb_rows=renamed("7100", "<script>alert(1)</script>"))
    html = render_html(run_folder(folder))
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_a_formula_like_name_stays_text_in_the_workbook(tmp_path):
    folder = make_dataset(tmp_path, tb_rows=renamed("7100", "=1+1"))
    hashes = write_outputs(run_folder(folder), tmp_path / "out")
    assert set(hashes) == {RESULTS, PACK_HTML, PACK_XLSX, PACK_PDF, MAPPING_CSV}
    sheet = load_workbook(tmp_path / "out" / PACK_XLSX)["Mapping"]
    (cell,) = [cell for row in sheet.iter_rows() for cell in row if cell.value == "=1+1"]
    assert cell.data_type == "s"


def test_outputs_are_identical_across_runs(tmp_path):
    folder = make_dataset(tmp_path / "set")
    first = write_outputs(run_folder(folder), tmp_path / "one")
    second = write_outputs(run_folder(folder), tmp_path / "two")
    assert first == second
    for name in (RESULTS, PACK_HTML):
        assert (tmp_path / "one" / name).read_bytes() == (tmp_path / "two" / name).read_bytes()
    assert xlsx_hash(tmp_path / "one" / PACK_XLSX) == first[PACK_XLSX]
    assert b"\r\n" not in (tmp_path / "one" / RESULTS).read_bytes()


def test_a_blocked_run_removes_an_old_workbook(tmp_path):
    out = tmp_path / "out"
    write_outputs(run_folder(make_dataset(tmp_path / "good")), out)
    toml = RUN_TOML.replace('approved_by = "B Reviewer"', 'approved_by = "A Preparer"')
    hashes = write_outputs(run_folder(make_dataset(tmp_path / "bad", toml=toml)), out)
    assert set(hashes) == {RESULTS, PACK_HTML}
    assert not (out / PACK_XLSX).exists()


def test_a_pl_amount_in_the_opening_balances_blocks(tmp_path):
    # Every period balances, but a P&L amount in the opening balances would break the
    # balance sheet identity. The opening balance control names the account before that.
    rows = [
        *TB_ROWS,
        ("OPENING", "4000", "Sales", "", "100"),
        ("OPENING", "1100", "Trade debtors", "100", ""),
    ]
    result = run_folder(make_dataset(tmp_path, tb_rows=rows))
    blocking = [item for item in result.packs.findings if item.blocks]
    assert [(item.code, item.account_code, item.amount) for item in blocking] == [
        ("opening_on_pl", "4000", Decimal(-100))
    ]
    assert not result.approved and result.statements is None


def test_the_workbook_bytes_are_stable(tmp_path):
    folder = make_dataset(tmp_path / "set")
    write_outputs(run_folder(folder), tmp_path / "one")
    write_outputs(run_folder(folder), tmp_path / "two")
    one, two = (tmp_path / name / PACK_XLSX for name in ("one", "two"))
    assert one.read_bytes() == two.read_bytes()


def test_a_quarterly_run_in_thousands_says_so(tmp_path):
    moved = {"2026-01": "2025-12", "2026-02": "2026-03"}
    toml = RUN_TOML.replace(
        'first = "2026-01"\nreporting = "2026-02"',
        'first = "2025-12"\nreporting = "2026-03"\nevery = 3',
    ).replace('currency = "GBP"', 'currency = "GBP"\namounts_in = "thousands"')
    tb = [(moved.get(row[0], row[0]), *row[1:]) for row in TB_ROWS]
    budget = [(moved[row[0]], *row[1:]) for row in BUDGET_ROWS]
    folder = make_dataset(tmp_path / "set", tb_rows=tb, budget_rows=budget, toml=toml)
    result = run_folder(folder)
    assert result.approved
    assert result.month_commentary[0].startswith("The period shows a profit of £2,000k")
    html = render_html(result)
    assert "Quarter actual" in html and "Month actual" not in html
    assert "Management pack for the quarter to March 2026" in html
    assert "year to date from October 2025" in html
    assert "Amounts in GBP thousands." in html
    assert results_document(result)["amounts_in"] == "thousands"
    write_outputs(result, tmp_path / "out")
    sheet = load_workbook(tmp_path / "out" / PACK_XLSX)["P&L"]
    assert sheet["C1"].value == "Quarter actual"


def test_an_annual_run_reports_the_year(tmp_path):
    toml = RUN_TOML.replace(
        'first = "2026-01"\nreporting = "2026-02"',
        'first = "2025-12"\nreporting = "2025-12"\nevery = 12',
    )
    tb = [("2025-12", *row[1:]) if row[0] == "2026-01" else row for row in TB_ROWS
          if row[0] != "2026-02"]  # fmt: skip
    budget = [("2025-12", *row[1:]) for row in BUDGET_ROWS if row[0] == "2026-01"]
    result = run_folder(make_dataset(tmp_path, tb_rows=tb, budget_rows=budget, toml=toml))
    assert result.approved
    html = render_html(result)
    assert "Year actual" in html and "Management pack for the year to December 2025" in html
    assert "year to date from January 2025" in html
    assert results_document(result)["every"] == 12


def test_a_monthly_run_in_units_keeps_the_month_wording(tmp_path):
    html = render_html(run_folder(make_dataset(tmp_path)))
    assert "Month actual" in html and "Amounts in GBP." in html
