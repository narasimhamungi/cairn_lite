"""Choose the adapter for a file, or one that explains why the file is refused."""

from __future__ import annotations

from collections.abc import Iterator
from typing import ClassVar

from cairn_adapters.contract import (
    AdapterCapabilities,
    ConnectionResult,
    FileIssue,
    FileProfile,
    FileSourceProfile,
    FileType,
    RecordBatch,
    Severity,
    SourceAdapter,
)
from cairn_adapters.csv_adapter import CsvAdapter
from cairn_adapters.filetype import detect_file_type
from cairn_adapters.xlsx_adapter import XlsxAdapter

_REFUSALS = {
    FileType.LEGACY_XLS: (
        "legacy_xls",
        "Older .xls workbooks are not accepted. In Excel, use Save As and choose .xlsx.",
    ),
    FileType.UNSUPPORTED: (
        "unsupported_type",
        "This type of file is not accepted. Upload a CSV or an Excel .xlsx file.",
    ),
    FileType.EMPTY: ("empty_file", "The file is empty."),
    FileType.MISSING: ("file_missing", "The file could not be found or opened."),
}


class RefusingAdapter:
    """Meets the contract for a file Cairn will not read, so callers have one code path."""

    adapter_api: ClassVar[int] = 1

    def __init__(self, file_type: FileType) -> None:
        self._file_type = file_type
        self._code, self._message = _REFUSALS[file_type]

    def describe(self) -> AdapterCapabilities:
        return AdapterCapabilities(auth="none", incremental=False, file_types=())

    def test_connection(self, cfg: FileSourceProfile) -> ConnectionResult:
        return ConnectionResult(False, self._message)

    def discover(self, cfg: FileSourceProfile) -> FileProfile:
        issue = FileIssue(Severity.BLOCK, self._code, self._message)
        return FileProfile(self._file_type, (), (issue,))

    def extract(self, cfg: FileSourceProfile, dataset: str) -> Iterator[RecordBatch]:
        raise ValueError(self._message)

    def all_rows(self, cfg: FileSourceProfile, dataset: str) -> Iterator[tuple[object, ...]]:
        raise ValueError(self._message)

    def other_text(self, cfg: FileSourceProfile) -> Iterator[str]:
        raise ValueError(self._message)

    def fingerprint(self, cfg: FileSourceProfile) -> str:
        raise ValueError(self._message)


def adapter_for(cfg: FileSourceProfile) -> SourceAdapter:
    file_type = detect_file_type(cfg.path)
    if file_type is FileType.CSV:
        return CsvAdapter()
    if file_type is FileType.XLSX:
        return XlsxAdapter()
    return RefusingAdapter(file_type)
