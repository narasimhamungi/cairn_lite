"""XLSX workbooks. The archive is inspected first, because a workbook is a zip file.

Macros are never run, formulas are never evaluated, and cached values are read as saved. An
upload is inspected in a child process with time and memory limits (``cairn_core.data.isolation``,
08 section 12); a local ``cairn run`` reads its own files in-process.

A persons list that names nobody is allowed, because Google Sheets writes an empty one into every
export. Comments, threaded comments and a persons list that names anyone are refused.

A workbook's own ``<dimension>`` tag is never trusted, because a false one can hide cells from
every reader or make a tiny file expand into millions of blank cells.
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from itertools import count
from pathlib import PurePosixPath
from typing import ClassVar
from xml.etree.ElementTree import Element

from defusedxml import ElementTree as SafeXml
from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from cairn_adapters.contract import (
    AdapterCapabilities,
    ConnectionResult,
    DatasetProfile,
    FileIssue,
    FileProfile,
    FileSourceProfile,
    FileType,
    Limits,
    RecordBatch,
    Severity,
)
from cairn_adapters.csv_adapter import batches_of, file_sha256, size_issue
from cairn_adapters.profiling import NumberedRow, scan_table, split_header

_MAIN_NAMESPACE = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_NESTED_SUFFIXES = (".zip", ".xlsx", ".xlsm", ".gz", ".7z", ".rar", ".tar")
_ACTIVE_CONTENT = (
    ("vbaProject.bin", "macros_present", "The workbook contains macros. They are never run."),
    ("xl/externalLinks/", "external_link_present", "The workbook links to external files."),
    ("oleObject", "ole_object_present", "The workbook has embedded objects. They are ignored."),
)
_COMMENT_PARTS = ("xl/comments", "xl/threadedComments/")
_PERSONS_PART = "xl/persons/"
_SKIPPED_TEXT_PARTS = ("xl/worksheets/", "xl/styles.xml", "xl/theme/")
_HEADER_FOOTER_TAGS = tuple(
    f"{_MAIN_NAMESPACE}{page}{part}"
    for page in ("odd", "even", "first")
    for part in ("Header", "Footer")
)


def _block(code: str, message: str, location: str | None = None) -> FileIssue:
    return FileIssue(Severity.BLOCK, code, message, location)


def _archive_issues(archive: zipfile.ZipFile, limits: Limits) -> list[FileIssue]:
    """Checked from the zip directory alone, so nothing is decompressed yet."""
    entries = archive.infolist()
    issues = []
    if len(entries) > limits.max_zip_entries:
        issues.append(
            _block("zip_entries", f"The workbook has {len(entries):,} internal files, too many.")
        )
    uncompressed = sum(entry.file_size for entry in entries)
    compressed = sum(entry.compress_size for entry in entries)
    if uncompressed > limits.max_uncompressed_bytes:
        issues.append(
            _block("zip_too_large", f"The workbook expands to {uncompressed:,} bytes, too large.")
        )
    if compressed and uncompressed / compressed > limits.max_compression_ratio:
        issues.append(
            _block("zip_ratio", "The workbook is compressed unusually tightly, so was refused.")
        )
    for entry in entries:
        name = entry.filename
        if entry.file_size > limits.max_zip_entry_bytes:
            issues.append(
                _block("zip_entry_too_large", "One part of the workbook expands too far.", name)
            )
        if ".." in PurePosixPath(name).parts or name.startswith(("/", "\\")) or "\\" in name:
            issues.append(_block("zip_unsafe_path", "The workbook has an unsafe path.", name))
        if name.lower().endswith(_NESTED_SUFFIXES):
            issues.append(_block("nested_archive", "The workbook embeds another archive.", name))
    return issues


def _active_content_issues(archive: zipfile.ZipFile) -> list[FileIssue]:
    names = archive.namelist()
    return [
        FileIssue(Severity.WARN, code, message)
        for marker, code, message in _ACTIVE_CONTENT
        if any(marker in name for name in names)
    ]


def _names_nobody(archive: zipfile.ZipFile, part: str) -> bool:
    """True for a persons list with no one in it, which Google Sheets writes into every
    export. A list that cannot be read is treated as naming someone.
    """
    try:
        with archive.open(part) as handle:
            root = SafeXml.parse(handle).getroot()
        return root is not None and len(root) == 0
    except Exception:  # anything unreadable is refused, as a comment would be
        return False


def _is_comment_part(archive: zipfile.ZipFile, name: str) -> bool:
    if name.startswith(_PERSONS_PART):
        return not _names_nobody(archive, name)
    return name.startswith(_COMMENT_PARTS)


def _comment_issues(archive: zipfile.ZipFile) -> list[FileIssue]:
    """A comment records its author's name by design, and can hold anything else."""
    if any(_is_comment_part(archive, name) for name in archive.namelist()):
        return [
            _block(
                "comments_present",
                "The workbook has cell comments, which record people's names. Please delete the "
                "comments and upload it again.",
            )
        ]
    return []


def _worksheet_parts(archive: zipfile.ZipFile) -> list[str]:
    return [
        name
        for name in archive.namelist()
        if name.startswith("xl/worksheets/") and name.endswith(".xml")
    ]


def _sheet_xml_issues(archive: zipfile.ZipFile) -> list[FileIssue]:
    """Read through defusedxml, which refuses entity tricks, and evaluate nothing."""
    issues = []
    for part in _worksheet_parts(archive):
        sheet = PurePosixPath(part).name
        merged = False
        with archive.open(part) as handle:
            for _event, element in SafeXml.iterparse(handle):
                if element.tag == f"{_MAIN_NAMESPACE}mergeCell":
                    merged = True
                elif element.tag == f"{_MAIN_NAMESPACE}c":
                    issue = _formula_issue(element, sheet)
                    if issue:
                        issues.append(issue)
                    element.clear()
        if merged:
            issues.append(
                FileIssue(
                    Severity.WARN,
                    "merged_cells",
                    "The sheet has merged cells, which can shift values between columns.",
                    sheet,
                )
            )
    return issues


def _formula_issue(cell: Element, sheet: str) -> FileIssue | None:
    if cell.find(f"{_MAIN_NAMESPACE}f") is None:
        return None
    value = cell.find(f"{_MAIN_NAMESPACE}v")
    if cell.get("t") == "str" or (value is not None and value.text):
        return None
    return _block(
        "formula_without_value",
        "A formula has no saved value, and Cairn never calculates formulas. Open the file in "
        "Excel, save it, and upload it again.",
        f"{sheet}!{cell.get('r')}",
    )


def _rows_of(sheet: Worksheet) -> Iterator[tuple[object, ...]]:
    sheet.reset_dimensions()  # type: ignore[attr-defined]
    return sheet.iter_rows(values_only=True)


def _numbered(sheet: Worksheet) -> Iterator[NumberedRow]:
    return zip(count(1), _rows_of(sheet), strict=False)


class XlsxAdapter:
    adapter_api: ClassVar[int] = 1

    def describe(self) -> AdapterCapabilities:
        return AdapterCapabilities(auth="none", incremental=False, file_types=(FileType.XLSX,))

    def test_connection(self, cfg: FileSourceProfile) -> ConnectionResult:
        return ConnectionResult(True, f"Readable, {cfg.path.stat().st_size:,} bytes.")

    def fingerprint(self, cfg: FileSourceProfile) -> str:
        return file_sha256(cfg.path)

    def discover(self, cfg: FileSourceProfile) -> FileProfile:
        def result(issues: list[FileIssue]) -> FileProfile:
            return FileProfile(FileType.XLSX, (), tuple(issues))

        oversize = size_issue(cfg)
        if oversize:
            return result([oversize])
        unreadable = _block("unparseable", "The workbook is damaged or could not be read.")
        try:
            with zipfile.ZipFile(cfg.path) as archive:
                archive_issues = _archive_issues(archive, cfg.limits)
                if archive_issues:
                    return result(archive_issues)
                issues = [
                    *_active_content_issues(archive),
                    *_comment_issues(archive),
                    *_sheet_xml_issues(archive),
                ]
                part_count = len(_worksheet_parts(archive))
            datasets, table_issues = self._scan_sheets(cfg, part_count)
        except Exception:
            # A hostile file can raise almost anything from the parsers, and any of it means
            # refuse. The exception text is not kept, because it can quote file content.
            return result([unreadable])
        return FileProfile(FileType.XLSX, datasets, tuple(issues + table_issues))

    def _scan_sheets(
        self, cfg: FileSourceProfile, part_count: int
    ) -> tuple[tuple[DatasetProfile, ...], list[FileIssue]]:
        workbook = load_workbook(cfg.path, read_only=True, data_only=True)
        try:
            sheets = workbook.worksheets
            if len(sheets) > cfg.limits.max_sheets:
                return (), [
                    _block("too_many_sheets", f"The workbook has {len(sheets)} sheets, too many.")
                ]
            if part_count > len(sheets):
                return (), [
                    _block(
                        "unlisted_sheet",
                        "The workbook holds a sheet it does not list, so it cannot all be checked.",
                    )
                ]
            datasets: list[DatasetProfile] = []
            issues: list[FileIssue] = []
            for number, sheet in enumerate(sheets, start=1):
                rows = list(_first_row(sheet))
                if not rows:
                    continue  # a blank sheet is common and holds nothing to profile
                dataset, sheet_issues = scan_table(
                    sheet.title,
                    _numbered(sheet),
                    cfg.limits,
                    line_label=f"sheet {number} row",
                    where=f"sheet {number}",
                    warn_short_rows=False,  # a workbook stores no empty trailing cells
                )
                issues += sheet_issues
                if dataset:
                    datasets.append(dataset)
            return tuple(datasets), issues
        finally:
            workbook.close()

    def extract(self, cfg: FileSourceProfile, dataset: str) -> Iterator[RecordBatch]:
        workbook = load_workbook(cfg.path, read_only=True, data_only=True)
        try:
            if dataset not in workbook.sheetnames:
                raise ValueError(f"The workbook has no sheet named '{dataset}'.")
            sheet = workbook[dataset]
            header, data = split_header(_numbered(sheet))
            if header is None:
                raise ValueError(f"No header row was found in '{dataset}'.")
            yield from batches_of(dataset, header.names, data)
        finally:
            workbook.close()

    def all_rows(self, cfg: FileSourceProfile, dataset: str) -> Iterator[tuple[object, ...]]:
        """Every row of a sheet, including titles above the header."""
        workbook = load_workbook(cfg.path, read_only=True, data_only=True)
        try:
            yield from _rows_of(workbook[dataset])
        finally:
            workbook.close()

    def other_text(self, cfg: FileSourceProfile) -> Iterator[str]:
        """Text held outside the cells: sheet titles, unused shared strings, drawings, charts,
        defined names, and page headers and footers. File metadata is not included.
        """
        workbook = load_workbook(cfg.path, read_only=True, data_only=True)
        try:
            yield from workbook.sheetnames
        finally:
            workbook.close()
        with zipfile.ZipFile(cfg.path) as archive:
            for part in archive.namelist():
                if not part.endswith(".xml") or not part.startswith("xl/"):
                    continue
                in_sheet = part.startswith("xl/worksheets/")
                if not in_sheet and part.startswith(_SKIPPED_TEXT_PARTS):
                    continue
                with archive.open(part) as handle:
                    for _event, element in SafeXml.iterparse(handle):
                        wanted = not in_sheet or element.tag in _HEADER_FOOTER_TAGS
                        if wanted and element.text and element.text.strip():
                            yield element.text
                        element.clear()


def _first_row(sheet: Worksheet) -> Iterator[tuple[object, ...]]:
    """Yields one row if the sheet has any value at all."""
    for row in _rows_of(sheet):
        if any(value is not None for value in row):
            yield row
            return
