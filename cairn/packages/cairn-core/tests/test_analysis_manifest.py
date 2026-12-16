"""The run manifest, replay and the ``cairn`` command."""

import json

from analysis_support import RUN_TOML, make_dataset

from cairn_core.analysis.manifest import (
    MANIFEST,
    code_fingerprint,
    replay,
    run_and_record,
)
from cairn_core.cli import main


def test_the_manifest_holds_relative_paths_and_no_times(tmp_path):
    folder = make_dataset(tmp_path / "set")
    _, manifest = run_and_record(folder, tmp_path / "out")
    assert sorted(manifest["inputs"]) == ["budget.csv", "decisions.csv", "run.toml", "tb.csv"]
    text = (tmp_path / "out" / MANIFEST).read_text(encoding="utf-8")
    assert str(tmp_path) not in text and str(tmp_path).replace("\\", "/") not in text
    assert json.loads(text) == manifest
    assert manifest["approved"] is True
    assert set(manifest["outputs"]) == {
        "mapping.csv",
        "pack.html",
        "pack.pdf",
        "pack.xlsx",
        "results.json",
    }


def test_the_code_fingerprint_is_stable():
    assert code_fingerprint() == code_fingerprint()
    assert len(code_fingerprint()) == 64


def test_a_fresh_run_replays_identically(tmp_path):
    folder = make_dataset(tmp_path / "set")
    run_and_record(folder, tmp_path / "out")
    result = replay(folder, tmp_path / "out")
    assert result.identical and result.differences == ()


def test_an_edited_input_is_reported(tmp_path):
    folder = make_dataset(tmp_path / "set")
    run_and_record(folder, tmp_path / "out")
    with (folder / "budget.csv").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("2026-02,7100,Rent,1\n")
    result = replay(folder, tmp_path / "out")
    assert not result.identical
    assert "input changed: budget.csv" in result.differences


def test_an_edited_output_is_reported(tmp_path):
    folder = make_dataset(tmp_path / "set")
    run_and_record(folder, tmp_path / "out")
    path = tmp_path / "out" / "results.json"
    path.write_text(path.read_text(encoding="utf-8").replace("Test Ltd", "Other Ltd"), "utf-8")
    assert replay(folder, tmp_path / "out").differences == ("output differs: results.json",)


def test_a_folder_without_a_manifest_does_not_replay(tmp_path):
    folder = make_dataset(tmp_path / "set")
    assert not replay(folder, tmp_path / "empty").identical


def test_the_command_exit_codes(tmp_path, capsys):
    good = make_dataset(tmp_path / "good")
    out = tmp_path / "new" / "out"
    assert main(["run", str(good), "--out", str(out)]) == 0
    assert (out / "pack.html").is_file()
    assert main(["replay", str(good), str(out)]) == 0
    toml = RUN_TOML.replace('approved_by = "B Reviewer"', 'approved_by = "A Preparer"')
    blocked = make_dataset(tmp_path / "blocked", toml=toml)
    assert main(["run", str(blocked), "--out", str(tmp_path / "blocked_out")]) == 2
    assert main(["replay", str(blocked), str(out)]) == 3
    assert main(["run", str(tmp_path / "nowhere"), "--out", str(tmp_path / "x")]) == 1
    error = capsys.readouterr().err.strip().splitlines()
    assert len(error) == 1 and error[0].startswith("error: run.toml")
