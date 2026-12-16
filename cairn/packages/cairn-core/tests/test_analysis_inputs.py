"""Reading the trial balance and budget files a run names."""

from decimal import Decimal
from pathlib import Path

from analysis_support import TB_HEADER, TB_ROWS, write_csv, write_xlsx

from cairn_core.analysis.config import FileSpec
from cairn_core.analysis.inputs import SourceRow, load_file
from cairn_core.data.discovery import DatasetKind, TableLayout


def spec(path: Path, **extra: object) -> FileSpec:
    return FileSpec(file=path, ledger="main", entity="T1", **extra)  # type: ignore[arg-type]


def codes(issues):
    return [issue.code for issue in issues]


def test_a_debit_and_credit_trial_balance_is_read(tmp_path):
    loaded = load_file(spec(write_csv(tmp_path / "tb.csv", TB_HEADER, TB_ROWS)))
    assert loaded.issues == ()
    assert loaded.kind is DatasetKind.TRIAL_BALANCE
    assert loaded.layout is TableLayout.LONG
    assert loaded.row_count == len(TB_ROWS)
    first, second = loaded.rows[:2]
    assert (first.period, first.account_code, first.amount) == ("OPENING", "1200", Decimal(10000))
    assert (second.account_code, second.amount) == ("3000", Decimal(-10000))
    assert (first.ledger, first.entity) == ("main", "T1")
    assert loaded.debit_total == Decimal(
        10000 + 2000 + 1000 + 500 + 1500 + 2500 + 1000 + 500 + 2000
    )


def test_a_signed_amount_with_brackets_and_separators_is_read(tmp_path):
    path = write_csv(
        tmp_path / "tb.csv",
        ("Month", "Account Code", "Description", "Balance"),
        [("Jan-26", "4000", "Sales", "(1,250.00)"), ("Jan-26", "5000", "Purchases", "£1,250")],
    )
    loaded = load_file(spec(path))
    assert loaded.issues == ()
    assert [(row.period, row.amount) for row in loaded.rows] == [
        ("2026-01", Decimal("-1250.00")),
        ("2026-01", Decimal(1250)),
    ]


def test_a_months_across_budget_is_read_one_row_per_month(tmp_path):
    path = write_xlsx(
        tmp_path / "budget.xlsx",
        ("Code", "Account", "Jan-26", "Feb-26", "Total"),
        [(4000, "Sales", -5500, -5500.5, -11000.5), ("7100", "Rent", 500, None, 500)],
    )
    loaded = load_file(spec(path))
    assert loaded.issues == ()
    assert loaded.layout is TableLayout.MONTHS_ACROSS
    assert [(row.period, row.account_code, row.amount) for row in loaded.rows] == [
        ("2026-01", "4000", Decimal(-5500)),
        ("2026-02", "4000", Decimal("-5500.5")),
        ("2026-01", "7100", Decimal(500)),
    ]


def test_a_bad_amount_names_its_row_and_column(tmp_path):
    rows = [*TB_ROWS[:2], ("2026-01", "4000", "Sales", "", "n/a")]
    path = write_csv(tmp_path / "tb.csv", TB_HEADER, rows)
    # Text in the column makes discovery doubt it, so the run file confirms it.
    assert codes(load_file(spec(path)).issues) == ["role_unconfirmed"]
    loaded = load_file(spec(path, columns={"credit": "Credit"}))
    (issue,) = loaded.issues
    assert (issue.code, issue.blocks, issue.row, issue.column) == ("bad_amount", True, 4, "Credit")
    assert "n/a" not in issue.message


def test_a_blank_code_with_an_amount_blocks_and_a_blank_row_is_skipped(tmp_path):
    rows = [*TB_ROWS[:2], ("", "", "", "", ""), ("2026-01", "", "Mystery", "5", "")]
    loaded = load_file(spec(write_csv(tmp_path / "tb.csv", TB_HEADER, rows)))
    assert codes(loaded.issues) == ["missing_code"]
    assert len(loaded.rows) == 2


def test_an_unreadable_period_is_reported(tmp_path):
    rows = [*TB_ROWS[:2], ("Q1", "4000", "Sales", "", "5000")]
    loaded = load_file(spec(write_csv(tmp_path / "tb.csv", TB_HEADER, rows)))
    assert codes(loaded.issues) == ["bad_period"]
    assert loaded.issues[0].blocks


def test_a_file_the_adapter_refuses_is_reported(tmp_path):
    path = tmp_path / "tb.csv"
    path.write_bytes(b"PK\x03\x04 not really a csv")
    loaded = load_file(spec(path))
    assert codes(loaded.issues) == ["file_refused"]
    assert loaded.rows == ()


def test_a_column_named_in_the_run_file_wins_over_discovery(tmp_path):
    path = write_csv(
        tmp_path / "tb.csv",
        ("Period", "Ref", "Nominal Code", "Account Name", "Value"),
        [("2026-01", "A1", "4000", "Sales", "-5")],
    )
    loaded = load_file(spec(path, columns={"account_code": "Nominal Code", "amount": "Value"}))
    assert loaded.issues == ()
    assert (loaded.rows[0].account_code, loaded.rows[0].amount) == ("4000", Decimal(-5))


def test_a_missing_role_blocks(tmp_path):
    path = write_csv(
        tmp_path / "tb.csv",
        ("Nominal Code", "Account Name", "Debit", "Credit"),
        [("4000", "Sales", "", "5")],
    )
    loaded = load_file(spec(path))
    assert codes(loaded.issues) == ["role_unconfirmed"]
    assert loaded.issues[0].blocks
    assert loaded.rows == ()


def test_a_column_named_in_the_run_file_must_exist(tmp_path):
    path = write_csv(tmp_path / "tb.csv", TB_HEADER, TB_ROWS)
    loaded = load_file(spec(path, columns={"amount": "Net"}))
    assert codes(loaded.issues) == ["role_unconfirmed"]


def test_a_source_row_hides_the_account_name():
    row = SourceRow("main", "T1", "2026-01", "4000", "Secret customer", Decimal(1))
    assert "Secret" not in repr(row)


def test_the_layout_fingerprint_follows_the_column_names_not_the_amounts_or_order(tmp_path):
    first = load_file(spec(write_csv(tmp_path / "a.csv", TB_HEADER, TB_ROWS)))
    amounts = [(*row[:3], "1", "") if row[3] else (*row[:4], "1") for row in TB_ROWS]
    second = load_file(spec(write_csv(tmp_path / "b.csv", TB_HEADER, amounts)))
    reordered = load_file(
        spec(
            write_csv(
                tmp_path / "c.csv",
                [TB_HEADER[i] for i in (1, 0, 2, 3, 4)],
                [[row[i] for i in (1, 0, 2, 3, 4)] for row in TB_ROWS],
            )
        )
    )
    renamed = ("Period", "Account Code", *TB_HEADER[2:])
    moved = load_file(spec(write_csv(tmp_path / "d.csv", renamed, TB_ROWS)))
    assert len(first.layout_fingerprint) == 16
    assert first.layout_fingerprint == second.layout_fingerprint
    assert reordered.layout_fingerprint == first.layout_fingerprint
    assert moved.issues == () and moved.layout_fingerprint != first.layout_fingerprint
