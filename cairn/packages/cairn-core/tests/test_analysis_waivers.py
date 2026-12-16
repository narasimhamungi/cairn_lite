"""A run done under a waiver of separation of duties says so in every output."""

import json

import pytest
from analysis_support import RUN_TOML, make_dataset
from openpyxl import load_workbook

from cairn_core.analysis.config import ConfigError, WaiverNote, load_config
from cairn_core.analysis.outputs import results_json, write_outputs
from cairn_core.analysis.packs import PackCheck
from cairn_core.analysis.pdf import render_pdf
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.render import PACK_XLSX, render_html

LABEL = "Self-reviewed: segregation of duties not met for SOD-02, SOD-03"
WAIVERS = """
[[waiver]]
rule = "SOD-03"
reason = "One person keeps the books."
recorded_by = "A Preparer"
recorded_on = "2026-12-01"
acknowledged_by = "C Viewer"

[[waiver]]
rule = "SOD-02"
reason = "One person keeps the books, & signs them off."
recorded_by = "A Preparer"
recorded_on = "2026-12-01"
"""


def self_reviewed(rules: str = '["SOD-03", "SOD-02"]', waivers: str = WAIVERS) -> str:
    """The test run file, approved by its preparer under the waivers given."""
    return (
        RUN_TOML.replace(
            'approved_by = "B Reviewer"',
            f'approved_by = "A Preparer"\nself_reviewed = {rules}',
        )
        + waivers
    )


def test_the_run_file_names_each_rule_waived_and_describes_each_waiver(tmp_path):
    config = load_config(make_dataset(tmp_path, toml=self_reviewed()))
    assert config.self_reviewed == ("SOD-02", "SOD-03")
    assert config.waivers == (
        WaiverNote("SOD-02", "One person keeps the books, & signs them off.", "A Preparer",
                   "2026-12-01"),
        WaiverNote("SOD-03", "One person keeps the books.", "A Preparer", "2026-12-01",
                   "C Viewer"),
    )  # fmt: skip


def test_a_run_file_without_waivers_names_none(tmp_path):
    config = load_config(make_dataset(tmp_path))
    assert (config.self_reviewed, config.waivers) == ((), ())


@pytest.mark.parametrize(
    ("toml", "message"),
    [
        (self_reviewed('"SOD-03"'), "write a list of rules"),
        (self_reviewed('["SOD-04"]', ""), "SOD-04 can never be waived"),
        (self_reviewed('["SOD-01"]', ""), "not a rule a company can waive"),
        (self_reviewed('["SOD-03", "SOD-03"]'), "list each rule once"),
        (self_reviewed('["SOD-03"]'), "describe one waiver for each rule"),
        (self_reviewed('["SOD-02", "SOD-03", "SOD-07"]'), "describe one waiver for each rule"),
        (RUN_TOML + WAIVERS, "describe one waiver for each rule"),
        (self_reviewed(waivers=WAIVERS.replace("2026-12-01", "2026-W49-2", 1)), "YYYY-MM-DD"),
        (self_reviewed(waivers=WAIVERS.replace("2026-12-01", "2026-02-30", 1)), "YYYY-MM-DD"),
        (self_reviewed(waivers=WAIVERS.replace('"One person keeps the books."', '"  "', 1)),
         "waiver.reason: must be non-empty text"),
        (self_reviewed(waivers=WAIVERS.replace("rule =", "note = 1\nrule =", 1)),
         "waiver.note: unknown key"),
        (self_reviewed(waivers=WAIVERS.replace('rule = "SOD-03"', 'rule = "SOD-09"')),
         "SOD-09 can never be waived"),
        # A top-level key comes before the first table.
        ('waiver = "SOD-02"\n' + self_reviewed(waivers=""), "list each waiver as a"),
    ],
)  # fmt: skip
def test_a_waiver_the_run_file_cannot_back_up_is_refused(tmp_path, toml, message):
    with pytest.raises(ConfigError, match=message):
        load_config(make_dataset(tmp_path, toml=toml))


def test_the_preparer_who_approved_their_own_mapping_under_a_waiver_is_warned_not_blocked(
    tmp_path,
):
    result = run_folder(make_dataset(tmp_path, toml=self_reviewed()))
    four_eyes = [item for item in result.packs.findings if item.check is PackCheck.FOUR_EYES]
    assert [(item.code, item.blocks) for item in four_eyes] == [("self_reviewed", False)]
    assert result.approved


def test_a_waiver_of_another_rule_does_not_let_the_preparer_approve_the_mapping(tmp_path):
    waiver = WAIVERS.split("[[waiver]]")[2].replace("SOD-02", "SOD-07")
    result = run_folder(
        make_dataset(tmp_path, toml=self_reviewed('["SOD-07"]', "[[waiver]]" + waiver))
    )
    blocking = {(item.check, item.code) for item in result.packs.findings if item.blocks}
    assert blocking == {(PackCheck.FOUR_EYES, "same_person")}
    assert not result.approved


def test_every_output_carries_the_label_and_the_pack_lists_the_waivers(tmp_path):
    result = run_folder(make_dataset(tmp_path / "set", toml=self_reviewed()))
    html = render_html(result)
    assert f'<p class="warn"><strong>{LABEL}</strong></p>' in html
    assert "<h2>Waivers of separation of duties</h2>" in html
    assert "One person keeps the books, &amp; signs them off." in html  # escaped
    assert "C Viewer" in html and "Nobody else held a role." in html

    document = json.loads(results_json(result))
    assert document["self_reviewed"] == ["SOD-02", "SOD-03"]
    assert [waiver["rule"] for waiver in document["waivers"]] == ["SOD-02", "SOD-03"]
    assert document["waivers"][0]["acknowledged_by"] is None

    write_outputs(result, tmp_path / "out")
    book = load_workbook(tmp_path / "out" / PACK_XLSX, read_only=True)
    notes = [row[1] for row in book["Commentary"].iter_rows(values_only=True) if row[0] == "Note"]
    assert LABEL in notes
    listed = list(book["Waivers"].iter_rows(values_only=True))
    assert [row[0] for row in listed] == ["Rule", "SOD-02", "SOD-03"]
    assert listed[1][2] == "One person keeps the books, & signs them off."
    assert listed[1][5] == "Nobody else held a role." and listed[2][5] == "C Viewer"
    assert render_pdf(result).startswith(b"%PDF")


def test_a_reason_outside_latin_1_does_not_stop_the_pdf(tmp_path):
    toml = self_reviewed(waivers=WAIVERS.replace("keeps the books.", "keeps the books — €"))
    assert render_pdf(run_folder(make_dataset(tmp_path, toml=toml))).startswith(b"%PDF")


def test_a_run_without_waivers_carries_no_label(tmp_path):
    result = run_folder(make_dataset(tmp_path / "set"))
    assert "Self-reviewed" not in render_html(result)
    assert "Waivers of separation" not in render_html(result)
    document = json.loads(results_json(result))
    assert "self_reviewed" not in document and "waivers" not in document
    write_outputs(result, tmp_path / "out")
    assert "Waivers" not in load_workbook(tmp_path / "out" / PACK_XLSX, read_only=True).sheetnames
