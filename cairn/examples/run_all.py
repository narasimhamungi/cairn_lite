"""Run every example dataset, replay it, and score the mapping suggestions.

For each folder under ``examples/datasets`` this writes the pack, results and manifest to
``examples/outputs/<name>``, replays the run, and compares every suggestion with the
dataset's ``truth.csv``. The scores and headline figures go to ``examples/outputs/summary.json``.

The datasets are synthetic, so the scores show how the pipeline behaves on these inputs. They
are not a measure of accuracy on real ledgers.

Run from the ``cairn`` folder::

    uv run python examples/run_all.py
"""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

from cairn_core.analysis.manifest import replay, run_and_record

HERE = Path(__file__).resolve().parent
PRESELECTED_BANDS = ("auto_accept", "batch_confirm", "explicit_confirm")


def _truth(folder: Path) -> dict[tuple[str, str], str | None]:
    with (folder / "truth.csv").open(encoding="utf-8") as handle:
        return {
            (row["ledger"], row["account_code"]): row["line_code"] or None
            for row in csv.DictReader(handle)
        }


def _ratio(part: int, whole: int) -> str | None:
    return None if whole == 0 else str((Decimal(part) / Decimal(whole)).quantize(Decimal("0.001")))


def score(
    accounts: list[dict[str, object]], truth: dict[tuple[str, str], str | None]
) -> dict[str, object]:
    """How the suggestions compare with the right answers, before and after review."""
    known = [a for a in accounts if truth.get((str(a["ledger"]), str(a["account_code"])))]

    def right(account: dict[str, object], key: str) -> bool:
        return account[key] == truth[(str(account["ledger"]), str(account["account_code"]))]

    preselected = [a for a in known if a["preselected"]]
    automatic = [a for a in known if a["source"] == "accepted"]
    return {
        "accounts": len(accounts),
        "accounts_with_truth": len(known),
        "bands": dict(sorted(Counter(str(a["band"]) for a in accounts).items())),
        "suggested": sum(1 for a in known if a["suggested_line"]),
        "coverage": _ratio(sum(1 for a in known if a["suggested_line"]), len(known)),
        "top_suggestion_correct": sum(1 for a in known if right(a, "suggested_line")),
        "top_suggestion_accuracy": _ratio(
            sum(1 for a in known if right(a, "suggested_line")), len(known)
        ),
        "preselected": len(preselected),
        "preselected_correct": sum(1 for a in preselected if right(a, "suggested_line")),
        "preselect_precision": _ratio(
            sum(1 for a in preselected if right(a, "suggested_line")), len(preselected)
        ),
        "wrong_but_preselected": sum(1 for a in preselected if not right(a, "suggested_line")),
        "accepted_without_review": len(automatic),
        "accepted_and_wrong": sum(1 for a in automatic if not right(a, "final_line")),
        "reviewer_decisions": sum(1 for a in accounts if a["source"] == "reviewer"),
        "final_correct": sum(1 for a in known if right(a, "final_line")),
        "final_accuracy": _ratio(sum(1 for a in known if right(a, "final_line")), len(known)),
    }


def _headline(results: dict[str, object]) -> dict[str, object] | None:
    statements = results["statements"]
    if not isinstance(statements, dict):
        return None
    ytd = statements["year_to_date"]
    return {
        line: {key: ytd[line][key] for key in ("actual", "budget", "variance", "percent")}
        for line in ("PL.REV", "PL.GROSS", "PL.OPEX", "PL.PROFIT")
        if line in ytd
    }


def run_one(folder: Path, out: Path) -> dict[str, Any]:
    result, manifest = run_and_record(folder, out)
    outcome = replay(folder, out)
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    about = json.loads((folder / "dataset.json").read_text(encoding="utf-8"))
    findings = results["findings"]
    return {
        "name": folder.name,
        "title": about["title"],
        "description": about["description"],
        "company": results["company"],
        "months": results["months"],
        "approved": result.approved,
        "blocking": sorted({f["code"] for f in findings if f["blocks"]}),
        "warnings": sorted({f["code"] for f in findings if not f["blocks"]}),
        "findings": len(findings),
        "files": results["files"],
        "mapping": score(results["mapping"]["accounts"], _truth(folder)),
        "year_to_date": _headline(results),
        "commentary": results["commentary"],
        "replay_identical": outcome.identical,
        "replay_differences": list(outcome.differences),
        "outputs": manifest["outputs"],
        "inputs": manifest["inputs"],
    }


def run_all(datasets: Path, outputs: Path) -> dict[str, Any]:
    runs = [
        run_one(folder, outputs / folder.name)
        for folder in sorted(datasets.iterdir())
        if (folder / "run.toml").is_file()
    ]
    total: Counter[str] = Counter()
    for run in runs:
        for key, value in run["mapping"].items():
            if isinstance(value, int):
                total[key] += value
    summary = {
        "datasets": runs,
        "totals": {
            **dict(sorted(total.items())),
            "preselect_precision": _ratio(total["preselected_correct"], total["preselected"]),
            "top_suggestion_accuracy": _ratio(
                total["top_suggestion_correct"], total["accounts_with_truth"]
            ),
            "approved": sum(1 for run in runs if run["approved"]),
            "blocked": sum(1 for run in runs if not run["approved"]),
            "replays_identical": sum(1 for run in runs if run["replay_identical"]),
        },
        "code": json.loads((outputs / runs[0]["name"] / "manifest.json").read_text())["code"]
        if runs
        else None,
    }
    text = json.dumps(summary, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    (outputs / "summary.json").write_bytes(text.encode("utf-8"))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--datasets", type=Path, default=HERE / "datasets")
    parser.add_argument("--out", type=Path, default=HERE / "outputs")
    arguments = parser.parse_args()
    summary = run_all(arguments.datasets, arguments.out)
    for run in summary["datasets"]:
        status = "approved" if run["approved"] else "blocked: " + ", ".join(run["blocking"])
        mapping = run["mapping"]
        replayed = "identical" if run["replay_identical"] else "DIFFERS"
        print(
            f"{run['name']}: {status}; replay {replayed}; "
            f"preselect precision {mapping['preselect_precision']}, "
            f"{mapping['reviewer_decisions']} decisions"
        )


if __name__ == "__main__":
    main()
