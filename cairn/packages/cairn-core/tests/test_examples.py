"""The synthetic example datasets are reproducible and run end to end."""

import importlib.util
import sys
from pathlib import Path

from cairn_core.analysis.manifest import replay, run_and_record

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


def _module(name: str):
    spec = importlib.util.spec_from_file_location(f"cairn_examples_{name}", EXAMPLES / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_generator_gives_the_same_bytes_every_time(tmp_path):
    generate = _module("generate")
    first = generate.generate(tmp_path / "one")
    second = generate.generate(tmp_path / "two")
    assert first == second
    assert _files(tmp_path / "one") == _files(tmp_path / "two")
    assert set(first) == set(generate.DATASETS)


def test_the_committed_datasets_match_the_generator(tmp_path):
    generate = _module("generate")
    generate.generate(tmp_path)
    assert _files(tmp_path) == _files(EXAMPLES / "datasets")


def test_the_clean_dataset_runs_and_replays(tmp_path):
    generate = _module("generate")
    folder = tmp_path / "set"
    folder.mkdir()
    (folder / "decisions.csv").write_text("ledger,account_code,line_code\n", encoding="utf-8")
    generate.make_01(folder)
    truth = {("main", a.code): a.line for a in generate.SME_ACCOUNTS}
    generate.write_decisions(folder, truth)
    result, _ = run_and_record(folder, tmp_path / "out")
    assert result.approved
    assert result.statements is not None and result.statements.balance_check == 0
    assert all(a.final_line == truth[(a.ledger, a.account_code)] for a in result.accounts)
    assert replay(folder, tmp_path / "out").identical


def test_scoring_counts_right_and_wrong_suggestions():
    run_all = _module("run_all")
    truth = {("main", "1"): "A", ("main", "2"): "B", ("main", "3"): None}
    accounts = [
        {
            "ledger": "main",
            "account_code": "1",
            "suggested_line": "A",
            "band": "batch_confirm",
            "preselected": True,
            "source": "accepted",
            "final_line": "A",
        },
        {
            "ledger": "main",
            "account_code": "2",
            "suggested_line": "A",
            "band": "explicit_confirm",
            "preselected": True,
            "source": "reviewer",
            "final_line": "B",
        },
        {
            "ledger": "main",
            "account_code": "3",
            "suggested_line": None,
            "band": "unmapped",
            "preselected": False,
            "source": "none",
            "final_line": None,
        },
    ]
    score = run_all.score(accounts, truth)
    assert (score["accounts"], score["accounts_with_truth"]) == (3, 2)
    assert (score["preselected"], score["preselected_correct"]) == (2, 1)
    assert score["preselect_precision"] == "0.500"
    assert score["wrong_but_preselected"] == 1
    assert (score["reviewer_decisions"], score["final_accuracy"]) == (1, "1.000")
