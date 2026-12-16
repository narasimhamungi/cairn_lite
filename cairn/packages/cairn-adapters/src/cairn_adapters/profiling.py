"""Find the header and profile the columns of a table. Rules only, no AI (21 section 4.2)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import chain, islice

from cairn_adapters.contract import (
    ColumnProfile,
    DatasetProfile,
    FileIssue,
    Limits,
    Severity,
)

Row = tuple[object, ...]
NumberedRow = tuple[int, Row]

_HEADER_SCAN_ROWS = 20
_FINGERPRINT_SEPARATOR = "\x1f"

_PLAIN_NUMBER = re.compile(r"^[-(]?[£$€]?\d+(\.\d+)?\)?$")
_THOUSANDS_NUMBER = re.compile(r"^[-(]?[£$€]?\d{1,3}(,\d{3})+(\.\d+)?\)?$")
# 1.234 and 1,234 mean different things in different countries, so one alone proves nothing.
_COUNTRY_AMBIGUOUS_NUMBER = re.compile(r"^[-(]?[£$€]?\d{1,3}[.,]\d{3}\)?$")
_COMMA_DECIMAL = re.compile(r"^[-(]?[£$€]?\d{1,3}(\.\d{3})*,\d{1,2}\)?$")
_LEADING_ZERO_CODE = re.compile(r"^0\d+$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ].*)?$")
_SHORT_DATE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})$")

_NUMERIC_KINDS = frozenset({"number", "number_comma_decimal", "number_ambiguous"})
_DAY_MONTH_KINDS = frozenset({"date_dmy", "date_ambiguous"})
_MONTH_DAY_KINDS = frozenset({"date_mdy", "date_ambiguous"})


def is_empty(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _classify_short_date(day_or_month: int, month_or_day: int) -> str:
    if not (1 <= day_or_month <= 31 and 1 <= month_or_day <= 31):
        return "text"
    if day_or_month > 12 and month_or_day <= 12:
        return "date_dmy"
    if month_or_day > 12 and day_or_month <= 12:
        return "date_mdy"
    if day_or_month > 12:
        return "text"
    return "date_ambiguous"


def classify(value: object) -> str:
    """The kind of one cell, read without changing it."""
    if is_empty(value):
        return "empty"
    if isinstance(value, bool):
        return "text"
    if isinstance(value, int | float | Decimal):
        return "number"
    if isinstance(value, date):
        return "date_iso"
    text = str(value).strip()
    if _LEADING_ZERO_CODE.match(text):
        return "text"  # 0400 as a number would lose the zero and break the account mapping
    if _COUNTRY_AMBIGUOUS_NUMBER.match(text):
        return "number_ambiguous"
    if _PLAIN_NUMBER.match(text) or _THOUSANDS_NUMBER.match(text):
        return "number"
    if _COMMA_DECIMAL.match(text):
        return "number_comma_decimal"
    if _ISO_DATE.match(text):
        return "date_iso"
    short = _SHORT_DATE.match(text)
    if short:
        return _classify_short_date(int(short.group(1)), int(short.group(2)))
    return "text"


def _merge_kinds(kinds: set[str]) -> str:
    if not kinds:
        return "empty"
    if len(kinds) == 1:
        return next(iter(kinds))
    if kinds == {"number", "number_ambiguous"}:
        return "number"
    if kinds == {"number_comma_decimal", "number_ambiguous"}:
        return "number_comma_decimal"
    if kinds <= _DAY_MONTH_KINDS:
        return "date_dmy"
    if kinds <= _MONTH_DAY_KINDS:
        return "date_mdy"
    return "text"


_AMBIGUITY_MESSAGES = {
    "date_ambiguous": "has dates that could be day-first or month-first. Please confirm.",
    "number_ambiguous": "has numbers such as 1.234 or 1,234 whose meaning depends on the "
    "country. Please confirm the decimal separator.",
}


@dataclass(frozen=True)
class Header:
    line: int
    names: tuple[str, ...]


def _non_empty_count(row: Row) -> int:
    return sum(1 for value in row if not is_empty(value))


def _looks_like_header(row: Row, following: list[NumberedRow]) -> bool:
    cells = [value for value in row if not is_empty(value)]
    if all(classify(value) in _NUMERIC_KINDS for value in cells):
        return False
    if not following:
        return True
    # A title row such as "Company, ACME" has fewer cells than most of the rows after it.
    width = len(cells)
    fitting = sum(1 for _line, later in following if _non_empty_count(later) <= width)
    return fitting * 2 >= len(following)


def _column_names(row: Row) -> tuple[str, ...]:
    last = max(i for i, value in enumerate(row) if not is_empty(value))
    return tuple(
        str(value).strip() if not is_empty(value) else f"column_{i + 1}"
        for i, value in enumerate(row[: last + 1])
    )


def split_header(rows: Iterable[NumberedRow]) -> tuple[Header | None, Iterator[NumberedRow]]:
    """Find the header among the first rows. Returns it with the data rows that follow it."""
    non_blank = (item for item in rows if _non_empty_count(item[1]) > 0)
    window = list(islice(non_blank, _HEADER_SCAN_ROWS))
    for index, (line, row) in enumerate(window):
        if _looks_like_header(row, window[index + 1 :]):
            header = Header(line, _column_names(row))
            return header, chain(window[index + 1 :], non_blank)
    return None, chain(window, non_blank)


def fit_row(row: Row, width: int) -> Row | None:
    """A row at exactly the table's width, or None if it holds values beyond the last column."""
    if any(not is_empty(value) for value in row[width:]):
        return None
    return (row + (None,) * width)[:width] if len(row) < width else row[:width]


def layout_fingerprint(names: Iterable[str]) -> str:
    """Identifies a layout across periods: same columns in the same order, whatever the rows."""
    normalised = _FINGERPRINT_SEPARATOR.join(name.strip().lower() for name in names)
    return hashlib.sha256(normalised.encode()).hexdigest()


def _issue(severity: Severity, code: str, message: str, location: str | None) -> FileIssue:
    return FileIssue(severity, code, message, location)


def _header_issues(header: Header, where: str) -> list[FileIssue]:
    seen: set[str] = set()
    issues = []
    for position, name in enumerate(header.names, start=1):
        key = name.lower()
        if key in seen:
            issues.append(
                _issue(
                    Severity.WARN,
                    "duplicate_column",
                    f"Column {position} has the same name as an earlier column. Confirm which "
                    "one to use.",
                    where,
                )
            )
        seen.add(key)
    return issues


def scan_table(
    name: str,
    rows: Iterable[NumberedRow],
    limits: Limits,
    line_label: str = "line",
    where: str = "the file",
    warn_short_rows: bool = True,
) -> tuple[DatasetProfile | None, list[FileIssue]]:
    """Profile one table in a single pass. No cell values are kept.

    ``where`` labels findings, because a sheet's title is file content and could name a person.
    ``warn_short_rows`` is off for workbooks: a CSV row with too few values has lost delimiters,
    but a workbook row is only short because empty trailing cells are not stored.
    """
    header, data = split_header(rows)
    if header is None:
        return None, [
            _issue(
                Severity.BLOCK,
                "header_not_found",
                "No header row was found. Add a row of column names above the data.",
                where,
            )
        ]

    width = len(header.names)
    issues = _header_issues(header, f"{line_label} {header.line}")
    kinds: list[set[str]] = [set() for _ in header.names]
    non_empty = [0] * width
    row_count = wide = short = 0
    first_wide = first_short = None

    for line, row in data:
        row_count += 1
        if row_count > limits.max_rows:
            issues.append(
                _issue(
                    Severity.BLOCK,
                    "too_many_rows",
                    f"The file has more than the {limits.max_rows:,} rows allowed.",
                    where,
                )
            )
            break
        if row_count * width > limits.max_cells:
            issues.append(
                _issue(
                    Severity.BLOCK,
                    "too_many_cells",
                    f"The file has more than the {limits.max_cells:,} cells allowed.",
                    where,
                )
            )
            break
        fitted = fit_row(row, width)
        if fitted is None:
            wide += 1
            first_wide = first_wide or f"{line_label} {line}"
            continue
        if len(row) < width:
            short += 1
            first_short = first_short or f"{line_label} {line}"
        for position, value in enumerate(fitted):
            kind = classify(value)
            if kind != "empty":
                kinds[position].add(kind)
                non_empty[position] += 1

    if wide:
        issues.append(
            _issue(
                Severity.BLOCK,
                "row_width_mismatch",
                f"{wide} row(s) have more values than the {width} columns in the header.",
                first_wide,
            )
        )
    if short and warn_short_rows:
        issues.append(
            _issue(
                Severity.WARN,
                "row_short",
                f"{short} row(s) have fewer values than the {width} columns in the header.",
                first_short,
            )
        )
    if row_count == 0:
        issues.append(
            _issue(Severity.BLOCK, "no_data_rows", "The header has no data rows under it.", where)
        )

    columns = tuple(
        ColumnProfile(column, position, _merge_kinds(kinds[position]), non_empty[position])
        for position, column in enumerate(header.names)
    )
    issues += [
        _issue(
            Severity.WARN,
            column.inferred_type,
            f"Column {column.position + 1} {_AMBIGUITY_MESSAGES[column.inferred_type]}",
            where,
        )
        for column in columns
        if column.inferred_type in _AMBIGUITY_MESSAGES
    ]
    profile = DatasetProfile(
        name=name,
        header_row=header.line,
        columns=columns,
        row_count=row_count,
        layout_fingerprint=layout_fingerprint(header.names),
    )
    return profile, issues
