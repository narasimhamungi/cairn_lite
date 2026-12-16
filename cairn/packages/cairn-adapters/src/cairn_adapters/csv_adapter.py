"""CSV and delimited text files. Values come through exactly as written in the file."""

from __future__ import annotations

import codecs
import csv
import hashlib
import io
from collections import Counter
from collections.abc import Iterator
from itertools import batched, islice
from pathlib import Path
from typing import ClassVar

from cairn_adapters.contract import (
    BATCH_ROWS,
    AdapterCapabilities,
    ConnectionResult,
    FileIssue,
    FileProfile,
    FileSourceProfile,
    FileType,
    RecordBatch,
    Severity,
)
from cairn_adapters.profiling import NumberedRow, Row, fit_row, scan_table, split_header

DATASET_NAME = "csv"
_DELIMITERS = (",", ";", "\t", "|")
_SNIFF_LINES = 20


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def size_issue(cfg: FileSourceProfile) -> FileIssue | None:
    size = cfg.path.stat().st_size
    if size <= cfg.limits.max_file_bytes:
        return None
    return FileIssue(
        Severity.BLOCK,
        "file_too_large",
        f"The file is {size:,} bytes, over the {cfg.limits.max_file_bytes:,} allowed.",
    )


def _decode(data: bytes) -> tuple[str, FileIssue | None]:
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig"), None
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16"), None
    try:
        return data.decode("utf-8"), None
    except UnicodeDecodeError:
        return data.decode("cp1252"), FileIssue(
            Severity.WARN,
            "encoding_assumed",
            "The file is not UTF-8, so it was read as Windows-1252. Check that symbols such as "
            "£ look right.",
        )


def _sniff_delimiter(text: str) -> tuple[str | None, bool]:
    """The delimiter that gives the most rows of one consistent width, and whether it's a tie."""
    scores: dict[str, int] = {}
    for delimiter in _DELIMITERS:
        lines = islice(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), _SNIFF_LINES)
        widths = Counter(len(row) for row in lines if row and len(row) > 1)
        if widths:
            scores[delimiter] = widths.most_common(1)[0][1]
    if not scores:
        return None, False
    best = max(scores.values())
    winners = [delimiter for delimiter, score in scores.items() if score == best]
    return winners[0], len(winners) > 1


def _numbered_rows(text: str, delimiter: str) -> Iterator[NumberedRow]:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    for row in reader:
        yield reader.line_num, tuple(row)


def _text_and_delimiter(cfg: FileSourceProfile) -> tuple[str, str]:
    text, _ = _decode(cfg.path.read_bytes())
    delimiter, _ = _sniff_delimiter(text)
    if delimiter is None:
        raise ValueError("No column delimiter was found.")
    return text, delimiter


def _block(code: str, message: str) -> FileIssue:
    return FileIssue(Severity.BLOCK, code, message)


class CsvAdapter:
    adapter_api: ClassVar[int] = 1

    def describe(self) -> AdapterCapabilities:
        return AdapterCapabilities(auth="none", incremental=False, file_types=(FileType.CSV,))

    def test_connection(self, cfg: FileSourceProfile) -> ConnectionResult:
        return ConnectionResult(True, f"Readable, {cfg.path.stat().st_size:,} bytes.")

    def fingerprint(self, cfg: FileSourceProfile) -> str:
        return file_sha256(cfg.path)

    def discover(self, cfg: FileSourceProfile) -> FileProfile:
        def result(*issues: FileIssue) -> FileProfile:
            return FileProfile(FileType.CSV, (), issues)

        oversize = size_issue(cfg)
        if oversize:
            return result(oversize)
        try:
            text, encoding_issue = _decode(cfg.path.read_bytes())
        except UnicodeError:
            return result(_block("unparseable", "The file's text encoding could not be read."))
        if "\x00" in text:
            return result(_block("unparseable", "The file contains NUL bytes, so isn't text."))

        issues: list[FileIssue] = [encoding_issue] if encoding_issue else []
        try:
            delimiter, tied = _sniff_delimiter(text)
            if delimiter is None:
                return result(
                    *issues,
                    _block(
                        "delimiter_not_found",
                        "No column delimiter was found. Expected commas, semicolons, tabs or "
                        "pipes between columns.",
                    ),
                )
            if tied:
                issues.append(
                    FileIssue(
                        Severity.WARN,
                        "delimiter_ambiguous",
                        f"More than one delimiter fits. Used {delimiter!r}: please confirm.",
                    )
                )
            dataset, table_issues = scan_table(
                DATASET_NAME, _numbered_rows(text, delimiter), cfg.limits
            )
        except csv.Error as error:
            return result(*issues, _block("unparseable", f"The file could not be read: {error}"))
        issues += table_issues
        return FileProfile(FileType.CSV, (dataset,) if dataset else (), tuple(issues))

    def extract(self, cfg: FileSourceProfile, dataset: str) -> Iterator[RecordBatch]:
        if dataset != DATASET_NAME:
            raise ValueError(f"A CSV file has one dataset, '{DATASET_NAME}', not '{dataset}'.")
        text, delimiter = _text_and_delimiter(cfg)
        header, data = split_header(_numbered_rows(text, delimiter))
        if header is None:
            raise ValueError("No header row was found.")
        yield from batches_of(DATASET_NAME, header.names, data)

    def all_rows(self, cfg: FileSourceProfile, dataset: str) -> Iterator[Row]:
        """Every row, including titles above the header and values past the last column."""
        text, delimiter = _text_and_delimiter(cfg)
        for _line, row in _numbered_rows(text, delimiter):
            yield row

    def other_text(self, cfg: FileSourceProfile) -> Iterator[str]:
        """A CSV file holds nothing outside its rows."""
        return iter(())


def batches_of(
    dataset: str, names: tuple[str, ...], data: Iterator[NumberedRow]
) -> Iterator[RecordBatch]:
    start = 0
    for chunk in batched(data, BATCH_ROWS):
        rows: list[Row] = []
        for line, row in chunk:
            fitted = fit_row(row, len(names))
            if fitted is None:
                raise ValueError(f"Row {line} has values beyond the last column.")
            rows.append(fitted)
        yield RecordBatch(dataset, start, names, tuple(rows))
        start += len(rows)
