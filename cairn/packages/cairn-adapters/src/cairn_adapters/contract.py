"""The versioned contract every data-source adapter implements (06 section 4).

One deliberate difference from the sketch in 06: batches hold Python tuples, not Arrow. R1-lite is
Postgres-only, so Arrow would be a dependency with nothing to talk to. Moving to Arrow
needs only a new ``adapter_api`` version.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import ClassVar, Protocol

BATCH_ROWS = 1000


class FileType(StrEnum):
    CSV = "csv"
    XLSX = "xlsx"
    LEGACY_XLS = "legacy_xls"
    UNSUPPORTED = "unsupported"
    EMPTY = "empty"
    MISSING = "missing"


class Severity(StrEnum):
    INFO = "info"
    WARN = "warn"
    BLOCK = "block"


@dataclass(frozen=True)
class FileIssue:
    severity: Severity
    code: str
    message: str
    location: str | None = None


@dataclass(frozen=True)
class Limits:
    """Platform maximums (08 section 12). A company can lower these, not raise them."""

    max_file_bytes: int = 100 * 1024 * 1024
    max_rows: int = 2_000_000
    max_sheets: int = 50
    max_cells: int = 20_000_000
    max_zip_entries: int = 10_000
    max_uncompressed_bytes: int = 512 * 1024 * 1024
    max_zip_entry_bytes: int = 256 * 1024 * 1024
    max_compression_ratio: int = 200


@dataclass(frozen=True)
class FileSourceProfile:
    path: Path
    limits: Limits = Limits()


@dataclass(frozen=True)
class ColumnProfile:
    """Shape only, with no cell values kept.

    The name still comes from the file, and so can a dataset's name, so a profile is for
    showing to the uploader. Audit records and logs must not include it.
    """

    name: str
    position: int
    inferred_type: str
    non_empty: int


@dataclass(frozen=True)
class DatasetProfile:
    name: str
    header_row: int
    columns: tuple[ColumnProfile, ...]
    row_count: int
    layout_fingerprint: str


@dataclass(frozen=True)
class FileProfile:
    file_type: FileType
    datasets: tuple[DatasetProfile, ...]
    issues: tuple[FileIssue, ...]

    @property
    def blocked(self) -> bool:
        return any(issue.severity is Severity.BLOCK for issue in self.issues)


@dataclass(frozen=True)
class RecordBatch:
    """Source values exactly as read. Nothing here has been normalised."""

    dataset: str
    start_row: int
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]


@dataclass(frozen=True)
class AdapterCapabilities:
    auth: str
    incremental: bool
    file_types: tuple[FileType, ...]


@dataclass(frozen=True)
class ConnectionResult:
    ok: bool
    message: str


class SourceAdapter(Protocol):
    adapter_api: ClassVar[int]

    def describe(self) -> AdapterCapabilities: ...

    def test_connection(self, cfg: FileSourceProfile) -> ConnectionResult: ...

    def discover(self, cfg: FileSourceProfile) -> FileProfile: ...

    def extract(self, cfg: FileSourceProfile, dataset: str) -> Iterator[RecordBatch]: ...

    def all_rows(self, cfg: FileSourceProfile, dataset: str) -> Iterator[tuple[object, ...]]: ...

    def other_text(self, cfg: FileSourceProfile) -> Iterator[str]: ...

    def fingerprint(self, cfg: FileSourceProfile) -> str: ...
