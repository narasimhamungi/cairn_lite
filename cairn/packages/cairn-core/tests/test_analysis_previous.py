"""Comparing a run with the run before it."""

import json
from decimal import Decimal

import pytest
from analysis_support import BUDGET_ROWS, RUN_TOML, TB_ROWS, TRUTH, make_dataset

from cairn_core.analysis.outputs import RESULTS, write_outputs
from cairn_core.analysis.pipeline import run_folder
from cairn_core.analysis.review import ReviewError

JANUARY = RUN_TOML.replace('reporting = "2026-02"', 'reporting = "2026-01"')


def with_previous(toml=RUN_TOML):
    return toml.replace(
        'approved_by = "B Reviewer"', 'approved_by = "B Reviewer"\nprevious = "previous.json"'
    )


def january_run(tmp_path):
    """The January pack, run and written, as the reviewer had it a month ago."""
    rows = [row for row in TB_ROWS if row[0] in ("OPENING", "2026-01")]
    budget = [row for row in BUDGET_ROWS if row[0] == "2026-01"]
    folder = make_dataset(tmp_path / "january", tb_rows=rows, budget_rows=budget, toml=JANUARY)
    result = run_folder(folder)
    assert result.approved
    write_outputs(result, tmp_path / "january-out")
    return (tmp_path / "january-out" / RESULTS).read_bytes()


def february(tmp_path, previous, **changes):
    folder = make_dataset(tmp_path / "february", toml=with_previous(), **changes)
    (folder / "previous.json").write_bytes(previous)
    return run_folder(folder)


def changes(result):
    return [
        (item.code, item.account_code or item.line_code, item.period, item.amount)
        for item in result.packs.findings
        if item.check.value == "previous_run"
    ]


def test_the_next_month_with_nothing_restated_is_quiet(tmp_path):
    result = february(tmp_path, january_run(tmp_path))
    assert result.approved and changes(result) == []


def test_a_change_to_a_reported_month_is_named(tmp_path):
    rows = [
        (*row[:3], "600", "") if row[:2] == ("2026-01", "7100")
        else (*row[:3], "1400", "") if row[:2] == ("2026-01", "1200")
        else row
        for row in TB_ROWS
    ]  # fmt: skip
    result = february(tmp_path, january_run(tmp_path), tb_rows=rows)
    assert result.approved
    assert changes(result) == [
        ("restated_month", "PL.PREMISES.RENT", "2026-01", Decimal(100)),
        ("restated_balance", "BS.CA.BANK", "2026-01", Decimal(-100)),
    ]
    assert all(not item.blocks for item in result.packs.findings)


def test_new_gone_and_remapped_accounts_are_named(tmp_path):
    previous = json.loads(january_run(tmp_path))
    accounts = previous["mapping"]["accounts"]
    for item in accounts:
        if item["account_code"] == "7100":
            item["final_line"] = "PL.PREMISES.OTHER"
    accounts.append({**accounts[0], "account_code": "9999"})
    rows = [
        *TB_ROWS,
        ("2026-02", "8000", "Bank charges", "10", ""),
        ("2026-02", "1200", "Bank current account", "", "10"),
    ]
    found = changes(
        february(
            tmp_path,
            json.dumps(previous).encode("utf-8"),
            tb_rows=rows,
            decisions={**TRUTH, "8000": "PL.ADMIN.BANK"},
        )
    )
    assert [item[:2] for item in found if item[0] != "restated_month"] == [
        ("mapping_changed", "7100"),
        ("new_account", "8000"),
        ("account_gone", "9999"),
    ]


def test_a_moved_column_is_named(tmp_path):
    previous = json.loads(january_run(tmp_path))
    previous["files"][0]["layout_fingerprint"] = "0" * 16
    result = february(tmp_path, json.dumps(previous).encode("utf-8"))
    assert [(item.code, item.ledger) for item in result.packs.findings] == [
        ("layout_changed", "main")
    ]


def year_end(balance_sheet, profit):
    return {
        "company": "Test Ltd",
        "reporting": "2025-12",
        "months": [f"2025-{month:02d}" for month in range(1, 13)],
        "files": [],
        "mapping": {"accounts": []},
        "statements": {
            "actual_by_month": {},
            "balance_sheet": balance_sheet,
            "year_to_date": {"PL.PROFIT": {"actual": profit}},
        },
    }


def test_opening_balances_that_carry_last_years_close_are_quiet(tmp_path):
    previous = year_end({"BS.CA.BANK": "10000", "BS.EQUITY.SHARE_CAPITAL": "-10000"}, "0")
    found = changes(february(tmp_path, json.dumps(previous).encode("utf-8")))
    assert [item for item in found if item[0] == "opening_mismatch"] == []


def test_last_years_profit_must_reach_retained_earnings(tmp_path):
    previous = year_end(
        {"BS.CA.BANK": "12000", "BS.EQUITY.SHARE_CAPITAL": "-10000", "BS.EQUITY.DIVIDENDS": "500"},
        "-2500",
    )
    found = changes(february(tmp_path, json.dumps(previous).encode("utf-8")))
    assert [item for item in found if item[0] == "opening_mismatch"] == [
        ("opening_mismatch", "BS.CA.BANK", "OPENING", Decimal(-2000)),
        ("opening_mismatch", "BS.EQUITY.RETAINED", "OPENING", Decimal(2000)),
    ]


ANNUAL = RUN_TOML.replace(
    'first = "2026-01"\nreporting = "2026-02"',
    'first = "2026-12"\nreporting = "2026-12"\nevery = 12',
)


def annual_run(tmp_path, previous, rows=TB_ROWS, decisions=None):
    """This year as an annual run, checked against last year's annual run."""
    tb = [("2026-12", *row[1:]) if row[0] == "2026-01" else row for row in rows
          if row[0] != "2026-02"]  # fmt: skip
    budget = [("2026-12", *row[1:]) for row in BUDGET_ROWS if row[0] == "2026-01"]
    folder = make_dataset(
        tmp_path, tb_rows=tb, budget_rows=budget, decisions=decisions, toml=with_previous(ANNUAL)
    )
    (folder / "previous.json").write_text(json.dumps(previous), encoding="utf-8")
    return changes(run_folder(folder))


@pytest.mark.parametrize(
    ("balance_sheet", "profit", "expected"),
    [
        ({"BS.CA.BANK": "10000", "BS.EQUITY.SHARE_CAPITAL": "-10000"}, "0", []),
        (
            {"BS.CA.BANK": "12000", "BS.EQUITY.SHARE_CAPITAL": "-10000"},
            "-2000",
            [
                ("opening_mismatch", "BS.CA.BANK", "OPENING", Decimal(-2000)),
                ("opening_mismatch", "BS.EQUITY.RETAINED", "OPENING", Decimal(2000)),
            ],
        ),
    ],
)
def test_an_annual_run_carries_last_years_close(tmp_path, balance_sheet, profit, expected):
    previous = {**year_end(balance_sheet, profit), "every": 12, "months": ["2025-12"]}
    found = annual_run(tmp_path, previous)
    assert [item for item in found if item[0] == "opening_mismatch"] == expected


def test_a_balance_shown_on_the_other_side_carries_without_a_mismatch(tmp_path):
    # Last year closed with corporation tax of 300 recoverable, shown as an asset. This
    # year opens with the same debit on the tax account, so the rule moves it the same way.
    rows = [
        ("OPENING", "1200", "Bank current account", "9700", ""),
        ("OPENING", "2300", "Corporation tax", "300", ""),
        *TB_ROWS[1:],
    ]
    closing = {
        "BS.CA.BANK": "9700",
        "BS.CA.TAX_RECEIVABLE": "300",
        "BS.EQUITY.SHARE_CAPITAL": "-10000",
    }
    previous = {**year_end(closing, "0"), "every": 12, "months": ["2025-12"]}
    decisions = {**TRUTH, "2300": "BS.CL.CORPORATION_TAX"}
    found = annual_run(tmp_path, previous, rows, decisions)
    assert [item for item in found if item[0] == "opening_mismatch"] == []


def test_a_previous_run_for_another_company_or_a_later_period_is_refused(tmp_path):
    previous = json.loads(january_run(tmp_path))
    with pytest.raises(ReviewError, match="another company"):
        february(tmp_path / "a", json.dumps({**previous, "company": "Other Ltd"}).encode())
    with pytest.raises(ReviewError, match="later period"):
        february(tmp_path / "b", json.dumps({**previous, "reporting": "2026-03"}).encode())


@pytest.mark.parametrize("text", [b"not json", b"[]", b'{"company": "Test Ltd"}'])
def test_a_previous_file_that_is_not_a_run_is_refused(tmp_path, text):
    with pytest.raises(ReviewError, match=r"is not the results\.json of a Cairn run"):
        february(tmp_path, text)


@pytest.mark.parametrize(
    "change",
    [{"reporting": "2026-1"}, {"months": ["2026-13"]}, {"months": []}, {"every": 2}],
)
def test_a_previous_file_with_bad_periods_is_refused(tmp_path, change):
    previous = {**json.loads(january_run(tmp_path)), **change}
    with pytest.raises(ReviewError, match=r"is not the results\.json of a Cairn run"):
        february(tmp_path, json.dumps(previous).encode())


def test_the_previous_run_records_how_often_it_reports(tmp_path):
    assert json.loads(january_run(tmp_path))["every"] == 1


def test_a_quarterly_previous_run_is_not_compared_figure_by_figure(tmp_path):
    rows = [(*row[:3], "600", "") if row[:2] == ("2026-01", "7100") else row for row in TB_ROWS]
    previous = {**json.loads(january_run(tmp_path)), "every": 3}
    found = changes(february(tmp_path, json.dumps(previous).encode(), tb_rows=rows))
    assert [item for item in found if item[0].startswith("restated")] == []


def test_opening_balances_are_not_checked_after_a_run_that_did_not_end_a_year(tmp_path):
    previous = year_end({"BS.CA.BANK": "99999"}, "0")
    previous["months"] = previous["months"][6:]
    found = changes(february(tmp_path, json.dumps(previous).encode("utf-8")))
    assert [item for item in found if item[0] == "opening_mismatch"] == []


def test_a_blocked_run_still_names_what_changed(tmp_path):
    previous = json.loads(january_run(tmp_path))
    previous["files"][0]["layout_fingerprint"] = "0" * 16
    folder = make_dataset(
        tmp_path / "blocked",
        toml=with_previous().replace('approved_by = "B Reviewer"', 'approved_by = "A Preparer"'),
    )
    (folder / "previous.json").write_text(json.dumps(previous), encoding="utf-8")
    result = run_folder(folder)
    assert not result.approved
    assert "layout_changed" in [item.code for item in result.packs.findings]


def test_a_line_that_nets_to_nil_for_the_year_is_not_called_restated(tmp_path):
    # Advertising moves in January and reverses in February, so its year to date is nil.
    bank = {"2026-01": "1400", "2026-02": "2100"}
    rows = [
        *((*row[:3], bank[row[0]], "") if row[1] == "1200" and row[0] in bank else row
          for row in TB_ROWS),
        ("2026-01", "7300", "Advertising", "100", ""),
        ("2026-02", "7300", "Advertising", "", "100"),
    ]  # fmt: skip
    first = make_dataset(
        tmp_path / "first", tb_rows=rows, decisions={**TRUTH, "7300": "PL.SELLING.MARKETING"}
    )
    write_outputs(run_folder(first), tmp_path / "first-out")
    result = february(
        tmp_path,
        (tmp_path / "first-out" / RESULTS).read_bytes(),
        tb_rows=rows,
        decisions={**TRUTH, "7300": "PL.SELLING.MARKETING"},
    )
    assert result.approved and changes(result) == []
