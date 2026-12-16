"""Small dataset folders for the analysis tests."""

from __future__ import annotations

import csv
from collections.abc import Sequence
from pathlib import Path

from openpyxl import Workbook

TB_HEADER = ("Period", "Nominal Code", "Account Name", "Debit", "Credit")
TB_ROWS: list[tuple[str, str, str, str, str]] = [
    ("OPENING", "1200", "Bank current account", "10000", ""),
    ("OPENING", "3000", "Share capital", "", "10000"),
    ("2026-01", "4000", "Sales", "", "5000"),
    ("2026-01", "5000", "Purchases", "2000", ""),
    ("2026-01", "7000", "Gross wages", "1000", ""),
    ("2026-01", "7100", "Rent", "500", ""),
    ("2026-01", "1200", "Bank current account", "1500", ""),
    ("2026-02", "4000", "Sales", "", "6000"),
    ("2026-02", "5000", "Purchases", "2500", ""),
    ("2026-02", "7000", "Gross wages", "1000", ""),
    ("2026-02", "7100", "Rent", "500", ""),
    ("2026-02", "1200", "Bank current account", "2000", ""),
]
BUDGET_HEADER = ("Period", "Nominal Code", "Account Name", "Amount")
BUDGET_ROWS: list[tuple[str, str, str, str]] = [
    (period, code, name, amount)
    for period in ("2026-01", "2026-02")
    for code, name, amount in (
        ("4000", "Sales", "-5500"),
        ("5000", "Purchases", "2000"),
        ("7000", "Gross wages", "1000"),
        ("7100", "Rent", "500"),
    )
]
TRUTH: dict[str, str] = {
    "1200": "BS.CA.BANK",
    "3000": "BS.EQUITY.SHARE_CAPITAL",
    "4000": "PL.REV.GOODS",
    "5000": "PL.COGS.MATERIALS",
    "7000": "PL.STAFF.WAGES",
    "7100": "PL.PREMISES.RENT",
}
RUN_TOML = """\
[company]
name = "Test Ltd"
currency = "GBP"

[periods]
first = "2026-01"
reporting = "2026-02"

[materiality]
variance_amount = "400"
variance_percent = "5"
mapping_amount = "100000"

[review]
decisions = "decisions.csv"
prepared_by = "A Preparer"
approved_by = "B Reviewer"

[[actuals]]
file = "tb.csv"
ledger = "main"
entity = "T1"

[budget]
file = "budget.csv"
ledger = "main"
entity = "T1"
"""


def write_csv(path: Path, header: Sequence[str], rows: Sequence[Sequence[object]]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return path


def write_xlsx(
    path: Path, header: Sequence[str], rows: Sequence[Sequence[object]], sheet: str = "Budget"
) -> Path:
    book = Workbook()
    page = book.active
    assert page is not None
    page.title = sheet
    page.append(list(header))
    for row in rows:
        page.append(list(row))
    book.save(path)
    return path


def make_dataset(
    folder: Path,
    *,
    tb_rows: Sequence[Sequence[object]] = TB_ROWS,
    budget_rows: Sequence[Sequence[object]] = BUDGET_ROWS,
    decisions: dict[str, str] | None = None,
    toml: str = RUN_TOML,
) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    write_csv(folder / "tb.csv", TB_HEADER, tb_rows)
    write_csv(folder / "budget.csv", BUDGET_HEADER, budget_rows)
    chosen = TRUTH if decisions is None else decisions
    write_csv(
        folder / "decisions.csv",
        ("ledger", "account_code", "line_code"),
        [("main", code, line) for code, line in chosen.items()],
    )
    (folder / "run.toml").write_text(toml, encoding="utf-8", newline="\n")
    return folder
