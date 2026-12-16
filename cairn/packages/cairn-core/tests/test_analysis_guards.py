"""Files that balance but are read wrongly: reversed signs and year-to-date balances."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
from shutil import copytree

from cairn_core.analysis.pipeline import run_folder

EXAMPLE = Path(__file__).parents[3] / "examples" / "datasets" / "01_clean_sme"


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def _write(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _dataset(folder: Path) -> Path:
    copytree(EXAMPLE, folder)
    toml = (folder / "run.toml").read_text(encoding="utf-8")
    kept = [line for line in toml.splitlines() if not line.startswith("control_")]
    (folder / "run.toml").write_text("\n".join(kept) + "\n", encoding="utf-8")
    return folder


def _codes(folder: Path) -> set[str]:
    return {item.code for item in run_folder(folder).packs.findings if item.blocks}


def test_a_budget_typed_with_every_figure_positive_is_blocked(tmp_path: Path) -> None:
    folder = _dataset(tmp_path / "data")
    rows = _rows(folder / "budget.csv")
    for row in rows:
        row["Amount"] = str(abs(Decimal(row["Amount"])))
    _write(folder / "budget.csv", rows)

    assert "sign_convention" in _codes(folder)


def _cumulative(folder: Path) -> None:
    rows = _rows(folder / "trial_balance.csv")
    balances: dict[str, Decimal] = {}
    names: dict[str, str] = {}
    out = [row for row in rows if row["Period"] == "OPENING"]
    for month in sorted({row["Period"] for row in rows} - {"OPENING"}):
        for row in (row for row in rows if row["Period"] == month):
            code = row["Nominal Code"]
            moved = Decimal(row["Debit"] or 0) - Decimal(row["Credit"] or 0)
            balances[code] = balances.get(code, Decimal(0)) + moved
            names[code] = row["Account Name"]
        for code, value in balances.items():
            out.append(
                {
                    "Period": month,
                    "Nominal Code": code,
                    "Account Name": names[code],
                    "Debit": str(value) if value > 0 else "",
                    "Credit": str(-value) if value < 0 else "",
                }
            )
    _write(folder / "trial_balance.csv", out)


def test_year_to_date_balances_are_blocked(tmp_path: Path) -> None:
    folder = _dataset(tmp_path / "data")
    _cumulative(folder)

    assert "looks_cumulative" in _codes(folder)


def test_the_run_file_can_overrule_the_cumulative_guess(tmp_path: Path) -> None:
    folder = _dataset(tmp_path / "data")
    _cumulative(folder)
    toml = (folder / "run.toml").read_text(encoding="utf-8")
    toml = toml.replace("[[actuals]]", "[[actuals]]\nmovements = true")
    (folder / "run.toml").write_text(toml, encoding="utf-8")

    assert "looks_cumulative" not in _codes(folder)
