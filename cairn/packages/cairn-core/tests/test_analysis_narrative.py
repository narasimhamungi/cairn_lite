"""Keyed sentences, their evidence, and a reviewer's wording in the next version."""

import json
from decimal import Decimal

import pytest
from analysis_support import RUN_TOML, make_dataset
from openpyxl import load_workbook

from cairn_core.analysis.config import ConfigError, load_config
from cairn_core.analysis.outputs import results_json, write_outputs
from cairn_core.analysis.packs import PackCheck
from cairn_core.analysis.pdf import render_pdf
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.render import FINAL_IN_CAIRN, PACK_XLSX, render_html

WORDING = "Sales beat budget by £500 after a strong February."
REWORDED = """
[[narrative]]
section = "reporting_month"
line = "PL.REV"
text = "Sales beat budget by £500 after a strong February."
edited_by = "R Reviewer"
"""


def reviewed(narrative: str = REWORDED, review: str = 'version = 2\napproval = "mapping"') -> str:
    """The test run file, as the web app writes the next version of a pack."""
    return (
        RUN_TOML.replace('approved_by = "B Reviewer"', f'approved_by = "B Reviewer"\n{review}')
        + narrative
    )


def test_each_sentence_has_the_line_it_is_about_as_its_key(tmp_path):
    result = run_folder(make_dataset(tmp_path))
    assert [item.key for item in result.ytd_narrative] == ["PL.PROFIT", "PL.COGS"]
    assert [item.key for item in result.month_narrative] == ["PL.PROFIT", "PL.REV", "PL.COGS"]
    assert all(item.edited_by is None for item in result.month_narrative)


def test_each_sentence_comes_with_the_figures_it_is_built_from(tmp_path):
    document = json.loads(results_json(run_folder(make_dataset(tmp_path))))
    profit, revenue, _ = document["narrative"]["reporting_month"]
    assert profit["key"] == "PL.PROFIT" and profit["accounts"] == []
    assert "PL.PROFIT" in [line["line_code"] for line in profit["lines"]]

    # Revenue is shown positive, as the sentence shows it, and a better variance is positive.
    assert revenue["text"].startswith("Revenue was £6,000 against a budget of £5,500")
    line, goods = revenue["lines"]
    assert (line["line_code"], line["actual"], line["budget"], line["variance"]) == (
        "PL.REV", "6000", "5500", "500",
    )  # fmt: skip
    assert goods["line_code"] == "PL.REV.GOODS"
    assert revenue["accounts"] == [
        {"ledger": "main", "account_code": "4000", "line_code": "PL.REV.GOODS",
         "actual": "6000", "budget": "5500"},
    ]  # fmt: skip

    # The year to date adds both months up, and costs stay positive.
    _, costs = document["narrative"]["year_to_date"]
    assert costs["lines"][0]["actual"] == "4500" and costs["lines"][0]["variance"] == "-500"
    total = sum(Decimal(account["actual"]) for account in costs["accounts"])
    assert total == Decimal(costs["lines"][0]["actual"])
    assert "Purchases" not in json.dumps(document["narrative"])  # no account names


def test_a_zero_in_the_evidence_is_never_minus_zero(tmp_path):
    # Turning a credit line's zero the way the sentence shows it must not give "-0".
    document = json.loads(results_json(run_folder(make_dataset(tmp_path))))
    zeros = [
        figures[name]
        for part in document["narrative"].values()
        for sentence in part
        for figures in (*sentence["lines"], *sentence["accounts"])
        for name in ("actual", "budget", "variance")
        if name in figures and Decimal(figures[name]) == 0
    ]
    assert zeros and not [zero for zero in zeros if Decimal(zero).is_signed()]


def test_a_reviewers_wording_replaces_the_template_sentence_and_says_so(tmp_path):
    result = run_folder(make_dataset(tmp_path / "set", toml=reviewed()))
    assert result.approved and not result.packs.for_check(PackCheck.NARRATIVE)
    sentence = result.month_narrative[1]
    assert (sentence.key, sentence.text, sentence.edited_by) == ("PL.REV", WORDING, "R Reviewer")
    assert result.month_narrative[2].edited_by is None
    assert result.month_commentary[1] == WORDING

    html = render_html(result)
    assert f"{WORDING} <span" in html and "Reworded in review by R Reviewer." in html
    assert "Management pack for February 2026 · version 2" in html
    assert '<span class="badge ok">Validated</span>' in html and "Approved<" not in html
    assert "Prepared by A Preparer · mapping approved by B Reviewer" in html
    assert FINAL_IN_CAIRN in html

    document = json.loads(results_json(result))
    assert document["version"] == 2 and document["approval"] == "mapping"
    assert document["narrative"]["reporting_month"][1]["edited_by"] == "R Reviewer"
    assert document["commentary"]["reporting_month"][1] == WORDING

    write_outputs(result, tmp_path / "out")
    rows = list(load_workbook(tmp_path / "out" / PACK_XLSX, read_only=True)["Commentary"].values)
    assert rows[0] == ("Section", "Sentence", "Reworded in review by")
    assert ("February 2026", WORDING, "R Reviewer") in rows
    assert render_pdf(result).startswith(b"%PDF")


def test_a_wording_for_a_sentence_the_pack_no_longer_has_is_reported_not_used(tmp_path):
    unused = REWORDED.replace('"reporting_month"', '"year_to_date"')
    result = run_folder(make_dataset(tmp_path, toml=reviewed(unused)))
    (found,) = result.packs.for_check(PackCheck.NARRATIVE)
    assert (found.code, found.blocks, found.line_code) == ("edit_unused", False, "PL.REV")
    assert result.approved and WORDING not in result.ytd_commentary + result.month_commentary


def test_a_run_file_without_review_settings_keeps_its_wording(tmp_path):
    result = run_folder(make_dataset(tmp_path / "set"))
    html = render_html(result)
    assert '<span class="badge ok">Approved</span>' in html and "version" not in html
    assert "Prepared by A Preparer · approved by B Reviewer" in html
    assert FINAL_IN_CAIRN not in html and "Reworded" not in html
    document = json.loads(results_json(result))
    assert (document["version"], document["approval"]) == (1, "run")
    write_outputs(result, tmp_path / "out")
    sheet = load_workbook(tmp_path / "out" / PACK_XLSX, read_only=True)["Commentary"]
    assert next(sheet.values) == ("Section", "Sentence")


@pytest.mark.parametrize(
    ("narrative", "review", "message"),
    [
        (REWORDED.replace('"reporting_month"', '"month"'), "", "narrative.section"),
        (REWORDED.replace('"PL.REV"', '"4000"'), "", "narrative.line"),
        (REWORDED.replace(WORDING, " "), "", "narrative.text: must be non-empty"),
        (REWORDED.replace(WORDING, "Two\\nlines"), "", "one line of at most 500"),
        (REWORDED.replace(WORDING, "x" * 501), "", "one line of at most 500"),
        (REWORDED + REWORDED, "", "at most one sentence for each line"),
        (REWORDED.replace('edited_by = "R Reviewer"\n', ""), "", "narrative.edited_by"),
        (REWORDED + 'colour = "red"\n', "", "narrative.colour: unknown key"),
        ("", "version = 0", "review.version"),
        ("", 'version = "2"', "review.version"),
        ("", 'approval = "pack"', "review.approval"),
    ],
)
def test_the_run_file_refuses_a_narrative_it_cannot_use(tmp_path, narrative, review, message):
    folder = make_dataset(tmp_path, toml=reviewed(narrative, review))
    with pytest.raises(ConfigError, match=message):
        load_config(folder)
