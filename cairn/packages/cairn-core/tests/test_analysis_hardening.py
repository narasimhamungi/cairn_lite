"""Inputs found by the review of the core analysis that once crashed or were ignored."""

import zipfile
from decimal import Decimal

import pytest
from analysis_support import BUDGET_ROWS, RUN_TOML, TB_ROWS, make_dataset
from openpyxl import load_workbook

from cairn_core.analysis.config import load_config
from cairn_core.analysis.manifest import MANIFEST, replay, run_and_record
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.render import PACK_XLSX, _number
from cairn_core.analysis.review import ReviewError
from cairn_core.cli import main


def test_a_decision_row_with_too_many_cells_is_refused(tmp_path):
    folder = make_dataset(tmp_path)
    with (folder / "decisions.csv").open("a", encoding="utf-8") as handle:
        handle.write("main,9999,BS.CA.BANK,extra\n")
    with pytest.raises(ReviewError, match="more cells than columns"):
        run_folder(folder)


def test_a_decision_row_is_named_by_its_line_in_the_file(tmp_path):
    folder = make_dataset(tmp_path)
    (folder / "decisions.csv").write_text(
        "ledger,account_code,line_code\n\nmain,4000,\n", encoding="utf-8"
    )
    with pytest.raises(ReviewError, match="row 3 has no line_code"):
        run_folder(folder)


def test_a_control_character_in_a_name_does_not_stop_the_outputs(tmp_path):
    rows = [(r[0], r[1], "Trade\x01debtors", *r[3:]) if r[1] == "1200" else r for r in TB_ROWS]
    folder = make_dataset(tmp_path / "set", tb_rows=rows)
    out = tmp_path / "out"
    result, _ = run_and_record(folder, out)
    assert result.approved
    names = [
        cell.value for row in load_workbook(out / PACK_XLSX)["Mapping"].iter_rows() for cell in row
    ]
    assert "Trade�debtors" in names
    assert (out / MANIFEST).is_file() and replay(folder, out).identical


def test_a_management_file_with_the_wrong_columns_stops_the_run(tmp_path):
    toml = RUN_TOML.replace(
        'approved_by = "B Reviewer"', 'approved_by = "B Reviewer"\nmanagement = "m.csv"'
    )
    folder = make_dataset(tmp_path, toml=toml)
    (folder / "m.csv").write_text("line_code,amount\n", encoding="utf-8")
    assert load_config(folder).management == folder / "m.csv"
    with pytest.raises(ReviewError, match="the columns must be line_code, period, amount"):
        run_folder(folder)


def test_budget_amounts_do_not_make_an_account_material(tmp_path):
    big = [(*r[:3], "500000") if r[1] == "7100" else r for r in BUDGET_ROWS]
    result = run_folder(make_dataset(tmp_path, budget_rows=big))
    (rent,) = [a for a in result.accounts if a.account_code == "7100"]
    assert not rent.suggestion.is_material


def test_a_refused_file_reports_no_control_totals(tmp_path):
    toml = RUN_TOML.replace(
        'entity = "T1"\n\n[budget]', 'entity = "T1"\ncontrol_rows = 9\n\n[budget]'
    )
    folder = make_dataset(tmp_path, toml=toml)
    (folder / "tb.csv").write_bytes(b"\x00\x01\x02\xff")
    codes = {item.code for item in run_folder(folder).packs.findings}
    assert "file_refused" in codes
    assert not codes & {"control_rows_mismatch", "control_debits_mismatch"}


def test_a_small_negative_amount_shows_as_zero():
    assert _number(Decimal("-0.4")) == "0"
    assert _number(Decimal("-1234.6")) == "-1,235"


def test_workbook_entries_look_the_same_on_every_system(tmp_path):
    out = tmp_path / "out"
    run_and_record(make_dataset(tmp_path / "set"), out)
    with zipfile.ZipFile(out / PACK_XLSX) as book:
        assert {(i.create_system, i.external_attr) for i in book.infolist()} == {(3, 0o644 << 16)}


def test_an_output_folder_that_cannot_be_written_is_an_error(tmp_path, capsys):
    folder = make_dataset(tmp_path / "set")
    blocker = tmp_path / "taken"
    blocker.write_text("a file, not a folder", encoding="utf-8")
    assert main(["run", str(folder), "--out", str(blocker)]) == 1
    assert capsys.readouterr().err.startswith("error: ")
