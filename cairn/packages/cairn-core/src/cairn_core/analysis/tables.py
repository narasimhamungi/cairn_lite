"""Small CSV files a reviewer writes: decisions, prior mappings, rules, closing balances,
adjustments and management figures.

Each file has fixed columns in a fixed order. A file that cannot be read, or has the wrong
columns, stops the run with ``ReviewError``: it is a setup problem, not a finding.
"""

from __future__ import annotations

import csv
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from cairn_core.analysis.amounts import AmountError, parse_amount


class ReviewError(ValueError):
    """A reviewer, prior-mapping, rules or other review file cannot be read."""


def read_rows(path: Path, columns: tuple[str, ...]) -> list[tuple[int, dict[str, str]]]:
    """Each non-blank row with its line number in the file."""
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            if tuple(name.strip() for name in reader.fieldnames or ()) != columns:
                raise ReviewError(f"{path.name}: the columns must be {', '.join(columns)}")
            for row in reader:
                if None in row:
                    raise ReviewError(
                        f"{path.name}: row {reader.line_num} has more cells than columns"
                    )
                cells = {key.strip(): (value or "").strip() for key, value in row.items()}
                if any(cells.values()):
                    rows.append((reader.line_num, cells))
    except (OSError, UnicodeDecodeError, csv.Error):
        raise ReviewError(f"{path.name}: cannot be read") from None
    return rows


def require(row: dict[str, str], keys: Sequence[str], path: Path, number: int) -> None:
    for key in keys:
        if not row.get(key):
            raise ReviewError(f"{path.name}: row {number} has no {key}")


def amount_cell(row: dict[str, str], key: str, path: Path, number: int) -> Decimal:
    """An amount written the way the ledger files may write one, or ``ReviewError``."""
    try:
        amount = parse_amount(row[key])
    except AmountError:
        amount = None
    if amount is None:
        raise ReviewError(f"{path.name}: row {number} {key} is not an amount")
    return amount


_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _quoted(text: str) -> bool:
    return text.startswith((*_FORMULA_STARTS, "'"))


def spreadsheet_safe(text: str) -> str:
    """Text a spreadsheet opens as text: a leading formula character gets an apostrophe.

    Text that already starts with an apostrophe gets one too, so the change can be undone.
    """
    return f"'{text}" if _quoted(text) else text


def from_spreadsheet_safe(text: str) -> str:
    """The text ``spreadsheet_safe`` was given, so a written file reads back unchanged."""
    return text[1:] if text.startswith("'") and _quoted(text[1:]) else text
