"""CSV and XLSX adapters: refuse what is unsafe, report what is odd, and never alter a value."""

from __future__ import annotations

import zipfile
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

from cairn_adapters.contract import FileSourceProfile, Limits, Severity
from cairn_adapters.filetype import FileType, detect_file_type
from cairn_adapters.registry import adapter_for

TB_CSV = (
    "Trial Balance\n"
    "Period: March 2026\n"
    "\n"
    "Account Code,Account Name,Debit,Credit\n"
    '4000,Sales,,"1,250.50"\n'
    "5000,Cost of sales,800.00,\n"
    "6000,Rent,(450.50),\n"
)


def write(tmp_path: Path, name: str, content: str | bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def source(path: Path, limits: Limits | None = None) -> FileSourceProfile:
    return FileSourceProfile(path=path, limits=limits or Limits())


def discover(path: Path, limits: Limits | None = None):
    profile = source(path, limits)
    return adapter_for(profile).discover(profile)


def codes(result) -> set[str]:
    return {issue.code for issue in result.issues}


def rows_of(path: Path, dataset: str | None = None, limits: Limits | None = None) -> list[tuple]:
    profile = source(path, limits)
    adapter = adapter_for(profile)
    name = dataset or adapter.discover(profile).datasets[0].name
    return [row for batch in adapter.extract(profile, name) for row in batch.rows]


def make_xlsx(tmp_path: Path, name: str = "tb.xlsx", rows: list[list] | None = None) -> Path:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "TB"
    for row in rows or [["Account Code", "Account Name", "Amount"], ["4000", "Sales", 1250.5]]:
        sheet.append(row)
    path = tmp_path / name
    workbook.save(path)
    return path


def add_zip_entry(path: Path, entry: str, content: bytes = b"x") -> None:
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(entry, content)


# --- Type detection: by content, never by extension ------------------------------------


def test_csv_is_detected_by_content(tmp_path):
    assert detect_file_type(write(tmp_path, "a.txt", TB_CSV)) is FileType.CSV


def test_xlsx_is_detected_by_content_whatever_the_extension(tmp_path):
    path = make_xlsx(tmp_path)
    renamed = path.with_suffix(".csv")
    path.rename(renamed)
    assert detect_file_type(renamed) is FileType.XLSX


def test_text_named_xlsx_is_treated_as_text(tmp_path):
    assert detect_file_type(write(tmp_path, "fake.xlsx", TB_CSV)) is FileType.CSV


def test_legacy_xls_is_refused_with_export_instructions(tmp_path):
    path = write(tmp_path, "old.xls", bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 600)
    result = discover(path)
    assert result.blocked
    assert "xlsx" in next(i.message for i in result.issues if i.code == "legacy_xls").lower()


@pytest.mark.parametrize(
    ("name", "content"),
    [("run.exe", b"MZ\x90\x00" + b"\x00" * 100), ("doc.pdf", b"%PDF-1.7\n\x00binary")],
)
def test_other_binary_files_are_refused(tmp_path, name, content):
    result = discover(write(tmp_path, name, content))
    assert result.blocked
    assert "unsupported_type" in codes(result)


def test_a_plain_zip_that_is_not_a_workbook_is_refused(tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("readme.txt", "hello")
    assert "unsupported_type" in codes(discover(path))


def test_empty_file_is_refused(tmp_path):
    result = discover(write(tmp_path, "empty.csv", b""))
    assert result.blocked
    assert "empty_file" in codes(result)


def test_oversize_file_is_refused_before_parsing(tmp_path):
    result = discover(write(tmp_path, "big.csv", TB_CSV), Limits(max_file_bytes=10))
    assert result.blocked
    assert "file_too_large" in codes(result)


def test_a_missing_file_fails_the_connection_test(tmp_path):
    profile = source(tmp_path / "nope.csv")
    assert adapter_for(profile).test_connection(profile).ok is False


# --- CSV -------------------------------------------------------------------------------


def test_csv_finds_the_header_below_title_rows(tmp_path):
    dataset = discover(write(tmp_path, "tb.csv", TB_CSV)).datasets[0]
    assert dataset.header_row == 4
    assert [c.name for c in dataset.columns] == [
        "Account Code",
        "Account Name",
        "Debit",
        "Credit",
    ]
    assert dataset.row_count == 3


def test_csv_values_come_through_unaltered(tmp_path):
    """Source data is never altered. Normalising brackets and commas is a later, confirmed step."""
    rows = rows_of(write(tmp_path, "tb.csv", TB_CSV))
    assert rows[0] == ("4000", "Sales", "", "1,250.50")
    assert rows[2] == ("6000", "Rent", "(450.50)", "")


def test_csv_batches_cover_every_row_in_order(tmp_path):
    body = "A,B\n" + "".join(f"{i},x\n" for i in range(2500))
    path = write(tmp_path, "many.csv", body)
    profile = source(path)
    batches = list(adapter_for(profile).extract(profile, "csv"))
    assert len(batches) > 1
    assert [r[0] for b in batches for r in b.rows] == [str(i) for i in range(2500)]
    assert batches[1].start_row == batches[0].start_row + len(batches[0].rows)


@pytest.mark.parametrize(
    ("encoding", "text"),
    [
        ("utf-8-sig", "Code,Name\n1,Café\n"),
        ("utf-16", "Code,Name\n1,Café\n"),
        ("utf-8", "Code,Name\n1,Café\n"),
    ],
)
def test_csv_encodings_are_detected(tmp_path, encoding, text):
    path = write(tmp_path, "e.csv", text.encode(encoding))
    result = discover(path)
    assert result.datasets[0].columns[0].name == "Code"
    assert rows_of(path)[0] == ("1", "Café")


def test_csv_in_a_legacy_codepage_is_read_with_a_warning(tmp_path):
    path = write(tmp_path, "w.csv", "Code,Name\n1,Café £5\n".encode("cp1252"))
    result = discover(path)
    assert "encoding_assumed" in codes(result)
    assert not result.blocked
    assert rows_of(path)[0] == ("1", "Café £5")


@pytest.mark.parametrize(("delimiter", "name"), [(";", "semi"), ("\t", "tab"), ("|", "pipe")])
def test_csv_delimiters_are_detected(tmp_path, delimiter, name):
    body = f"Code{delimiter}Name\n1{delimiter}Sales\n2{delimiter}Rent\n"
    assert rows_of(write(tmp_path, f"{name}.csv", body))[1] == ("2", "Rent")


def test_single_column_csv_is_reported_rather_than_guessed(tmp_path):
    result = discover(write(tmp_path, "one.csv", "just some text\nmore text\n"))
    assert "delimiter_not_found" in codes(result)
    assert result.blocked


def test_a_row_with_the_wrong_number_of_columns_is_reported_with_its_line(tmp_path):
    result = discover(write(tmp_path, "bad.csv", "A,B\n1,2\n3,4,5\n"))
    issue = next(i for i in result.issues if i.code == "row_width_mismatch")
    assert issue.severity is Severity.BLOCK
    assert issue.location == "line 3"


def test_row_limit_blocks_rather_than_truncating(tmp_path):
    body = "A,B\n" + "1,2\n" * 50
    result = discover(write(tmp_path, "r.csv", body), Limits(max_rows=10))
    assert "too_many_rows" in codes(result)
    assert result.blocked


def test_an_oversized_field_blocks_rather_than_crashing(tmp_path):
    body = "A,B\n1," + "x" * 200_000 + "\n"
    assert "unparseable" in codes(discover(write(tmp_path, "f.csv", body)))


def test_nul_bytes_in_a_text_file_are_refused(tmp_path):
    result = discover(write(tmp_path, "n.csv", b"A,B\n1,\x002\n"))
    assert result.blocked


def test_duplicate_headers_are_reported(tmp_path):
    result = discover(write(tmp_path, "d.csv", "Amount,Amount\n1,2\n"))
    assert "duplicate_column" in codes(result)


def test_file_with_no_data_rows_is_blocked(tmp_path):
    result = discover(write(tmp_path, "h.csv", "A,B\n"))
    assert "no_data_rows" in codes(result)
    assert result.blocked


def test_file_with_only_numbers_has_no_header(tmp_path):
    result = discover(write(tmp_path, "n.csv", "1,2\n3,4\n"))
    assert "header_not_found" in codes(result)
    assert result.blocked


# --- Column profiling ------------------------------------------------------------------


def types_of(tmp_path: Path, body: str) -> dict[str, str]:
    dataset = discover(write(tmp_path, "p.csv", body)).datasets[0]
    return {c.name: c.inferred_type for c in dataset.columns}


def test_profile_recognises_finance_number_formats(tmp_path):
    types = types_of(
        tmp_path,
        'plain,commas,brackets,euro\n1.5,"1,250.50",(450.50),"1.234,50"\n-2,"-3,000",(1),"7,50"\n',
    )
    assert types == {
        "plain": "number",
        "commas": "number",
        "brackets": "number",
        "euro": "number_comma_decimal",
    }


def test_profile_treats_account_codes_with_leading_zeros_as_text(tmp_path):
    """0400 as a number would lose the zero and break the mapping to the chart of accounts."""
    assert types_of(tmp_path, "Code,X\n0400,a\n0500,b\n")["Code"] == "text"


def test_profile_recognises_iso_and_unambiguous_dates(tmp_path):
    types = types_of(tmp_path, "iso,dmy,mdy\n2026-03-31,31/03/2026,03/31/2026\n")
    assert types == {"iso": "date_iso", "dmy": "date_dmy", "mdy": "date_mdy"}


def test_ambiguous_dates_are_flagged_for_confirmation_not_guessed(tmp_path):
    result = discover(write(tmp_path, "d.csv", "When,X\n01/02/2026,a\n03/04/2026,b\n"))
    assert result.datasets[0].columns[0].inferred_type == "date_ambiguous"
    assert "date_ambiguous" in codes(result)


def test_mixed_column_falls_back_to_text(tmp_path):
    assert types_of(tmp_path, "M,X\n1,a\nabc,b\n")["M"] == "text"


def test_empty_column_is_reported_as_empty(tmp_path):
    dataset = discover(write(tmp_path, "p.csv", "A,B\n1,\n2,\n")).datasets[0]
    assert dataset.columns[1].inferred_type == "empty"
    assert dataset.columns[1].non_empty == 0
    assert dataset.columns[0].non_empty == 2


# --- Layout fingerprint ----------------------------------------------------------------


def test_same_layout_has_the_same_fingerprint_whatever_the_rows(tmp_path):
    a = discover(write(tmp_path, "a.csv", "Code,Name\n1,x\n")).datasets[0]
    b = discover(write(tmp_path, "b.csv", " code , NAME \n2,y\n3,z\n")).datasets[0]
    assert a.layout_fingerprint == b.layout_fingerprint


def test_changed_layout_has_a_different_fingerprint(tmp_path):
    a = discover(write(tmp_path, "a.csv", "Code,Name\n1,x\n")).datasets[0]
    b = discover(write(tmp_path, "b.csv", "Code,Name,Dept\n1,x,y\n")).datasets[0]
    c = discover(write(tmp_path, "c.csv", "Name,Code\nx,1\n")).datasets[0]
    assert len({a.layout_fingerprint, b.layout_fingerprint, c.layout_fingerprint}) == 3


def test_content_fingerprint_changes_with_the_bytes(tmp_path):
    a, b = (
        source(write(tmp_path, "a.csv", "A,B\n1,2\n")),
        source(write(tmp_path, "b.csv", "A,B\n1,3\n")),
    )
    assert adapter_for(a).fingerprint(a) != adapter_for(b).fingerprint(b)


# --- XLSX ------------------------------------------------------------------------------


def test_xlsx_discovers_each_sheet(tmp_path):
    workbook = openpyxl.Workbook()
    workbook.active.title = "TB"
    workbook["TB"].append(["Code", "Amount"])
    workbook["TB"].append(["4000", 10])
    other = workbook.create_sheet("Budget")
    other.append(["Code", "Budget"])
    other.append(["4000", 12])
    path = tmp_path / "two.xlsx"
    workbook.save(path)

    result = discover(path)
    assert [d.name for d in result.datasets] == ["TB", "Budget"]
    assert rows_of(path, "Budget") == [("4000", 12)]


def test_xlsx_finds_the_header_below_title_rows(tmp_path):
    path = make_xlsx(tmp_path, rows=[["Report"], [], ["Code", "Amount"], ["4000", 1.5]])
    dataset = discover(path).datasets[0]
    assert dataset.header_row == 3
    assert rows_of(path) == [("4000", 1.5)]


def test_xlsx_real_dates_and_numbers_are_profiled(tmp_path):
    path = make_xlsx(
        tmp_path,
        rows=[["When", "Amount"], [datetime(2026, 3, 31), 10.5], [datetime(2026, 4, 30), 3]],
    )
    types = {c.name: c.inferred_type for c in discover(path).datasets[0].columns}
    assert types == {"When": "date_iso", "Amount": "number"}


def test_a_requested_sheet_that_does_not_exist_raises(tmp_path):
    path = make_xlsx(tmp_path)
    with pytest.raises(ValueError, match="Nope"):
        rows_of(path, "Nope")


def test_too_many_sheets_is_blocked(tmp_path):
    workbook = openpyxl.Workbook()
    for i in range(3):
        workbook.create_sheet(f"S{i}")
    path = tmp_path / "s.xlsx"
    workbook.save(path)
    assert "too_many_sheets" in codes(discover(path, Limits(max_sheets=2)))


def test_too_many_cells_is_blocked(tmp_path):
    path = make_xlsx(tmp_path, rows=[["A", "B"], *[[i, i] for i in range(50)]])
    assert "too_many_cells" in codes(discover(path, Limits(max_cells=20)))


def test_zip_bomb_is_refused_before_parsing(tmp_path):
    path = make_xlsx(tmp_path)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/media/bomb.bin", b"\x00" * 5_000_000)
    result = discover(path, Limits(max_uncompressed_bytes=1_000_000))
    assert result.blocked
    assert "zip_too_large" in codes(result)
    assert result.datasets == ()


def test_extreme_compression_ratio_is_refused(tmp_path):
    path = make_xlsx(tmp_path)
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/media/squeezed.bin", b"\x00" * 2_000_000)
    assert "zip_ratio" in codes(discover(path, Limits(max_compression_ratio=50)))


def test_too_many_zip_entries_is_refused(tmp_path):
    path = make_xlsx(tmp_path)
    for i in range(5):
        add_zip_entry(path, f"xl/media/{i}.bin")
    assert "zip_entries" in codes(discover(path, Limits(max_zip_entries=5)))


def test_nested_archive_is_refused(tmp_path):
    path = make_xlsx(tmp_path)
    add_zip_entry(path, "xl/embeddings/inner.zip", b"PK\x03\x04rest")
    assert "nested_archive" in codes(discover(path))


def test_a_zip_entry_path_cannot_escape(tmp_path):
    path = make_xlsx(tmp_path)
    add_zip_entry(path, "../../evil.xml")
    result = discover(path)
    assert "zip_unsafe_path" in codes(result)
    assert result.blocked


@pytest.mark.parametrize(
    ("entry", "code"),
    [
        ("xl/vbaProject.bin", "macros_present"),
        ("xl/externalLinks/externalLink1.xml", "external_link_present"),
        ("xl/embeddings/oleObject1.bin", "ole_object_present"),
    ],
)
def test_active_content_is_recorded_and_never_run(tmp_path, entry, code):
    path = make_xlsx(tmp_path)
    add_zip_entry(path, entry)
    result = discover(path)
    issue = next(i for i in result.issues if i.code == code)
    assert issue.severity is Severity.WARN
    assert rows_of(path) == [("4000", "Sales", 1250.5)]


def test_formula_without_a_cached_value_is_a_finding(tmp_path):
    path = make_xlsx(tmp_path, rows=[["A", "B"], ["x", "=1+1"]])
    issue = next(i for i in discover(path).issues if i.code == "formula_without_value")
    assert issue.severity is Severity.BLOCK
    assert "B2" in issue.location


def test_formula_with_a_cached_value_reads_the_value_without_evaluating(tmp_path):
    path = make_xlsx(tmp_path, rows=[["A", "B"], ["x", "=1+1"]])
    rewrite_sheet(path, lambda xml: _cache_value(xml, b"99"))
    result = discover(path)
    assert "formula_without_value" not in codes(result)
    assert rows_of(path) == [("x", 99)]  # 99 is the cached value; evaluating would give 2


def _cache_value(xml: bytes, value: bytes) -> bytes:
    assert b"<f>1+1</f><v></v>" in xml or b"<f>1+1</f><v />" in xml or b"<f>1+1</f><v/>" in xml
    for empty in (b"<v></v>", b"<v />", b"<v/>"):
        xml = xml.replace(b"<f>1+1</f>" + empty, b"<f>1+1</f><v>" + value + b"</v>")
    return xml


def rewrite_sheet(path: Path, change) -> None:
    with zipfile.ZipFile(path) as archive:
        contents = {i.filename: archive.read(i.filename) for i in archive.infolist()}
    contents["xl/worksheets/sheet1.xml"] = change(contents["xl/worksheets/sheet1.xml"])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in contents.items():
            archive.writestr(name, data)


def test_merged_cells_are_flagged(tmp_path):
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["A", "B"])
    sheet.append(["x", "y"])
    sheet.merge_cells("A2:B2")
    path = tmp_path / "m.xlsx"
    workbook.save(path)
    assert "merged_cells" in codes(discover(path))


def test_xml_entity_expansion_is_refused(tmp_path):
    """Billion laughs: the parser must refuse it, not expand it (08 section 12)."""
    path = make_xlsx(tmp_path)
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;">]>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b'<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>&b;</t></is></c></row></sheetData>'
        b"</worksheet>"
    )
    rewrite_sheet(path, lambda _xml: bomb)
    result = discover(path)
    assert result.blocked
    assert "unparseable" in codes(result)


def test_a_corrupt_workbook_is_reported_not_raised(tmp_path):
    path = make_xlsx(tmp_path)
    rewrite_sheet(path, lambda _xml: b"<not valid xml")
    result = discover(path)
    assert result.blocked
    assert "unparseable" in codes(result)


# --- The adapter contract --------------------------------------------------------------


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_every_file_adapter_meets_the_contract(tmp_path, kind):
    path = make_xlsx(tmp_path) if kind == "xlsx" else write(tmp_path, "c.csv", TB_CSV)
    profile = source(path)
    adapter = adapter_for(profile)

    assert adapter.adapter_api == 1
    capabilities = adapter.describe()
    assert capabilities.incremental is False
    assert capabilities.auth == "none"
    assert adapter.test_connection(profile).ok is True

    result = adapter.discover(profile)
    assert not result.blocked
    assert result.file_type.value == kind

    dataset = result.datasets[0]
    batches = list(adapter.extract(profile, dataset.name))
    assert sum(len(b.rows) for b in batches) == dataset.row_count
    assert all(len(row) == len(dataset.columns) for b in batches for row in b.rows)
    assert batches[0].columns == tuple(c.name for c in dataset.columns)

    raw = list(adapter.all_rows(profile, dataset.name))
    assert len(raw) >= dataset.row_count + 1  # at least the header and every data row
    assert isinstance(list(adapter.other_text(profile)), list)

    assert len(adapter.fingerprint(profile)) == 64
