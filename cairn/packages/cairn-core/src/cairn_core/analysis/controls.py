"""Balance controls: the closing roll-forward, opening P&L balances and the budget lock.

- **Roll-forward.** When the run names a closing balance file, every account's opening balance
  plus its movements up to the reporting period must equal the closing balance the ledger
  reports. A movements export and a balances export of the same ledger then agree, or the run
  blocks with the difference per account.
- **Opening P&L.** A P&L account cannot carry an opening balance: last year's profit belongs in
  retained earnings. The run blocks and names the account.
- **Budget lock.** A budget with ``locked_sha256`` must be byte for byte the file that was
  approved, so variances are always against the baseline that was signed off.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from cairn_core.analysis.config import OPENING, RunConfig
from cairn_core.analysis.inputs import LoadedFile
from cairn_core.analysis.packs import PackCheck, PackFinding, finding, in_run
from cairn_core.analysis.tables import amount_cell, read_rows, require
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic
from cairn_core.mapping.validate import MappingLine

CLOSING_COLUMNS = ("ledger", "account_code", "balance")


@dataclass(frozen=True, slots=True)
class ClosingBalance:
    """An account's balance at the reporting period, debit positive, as the ledger reports it."""

    ledger: str
    account_code: str
    balance: Decimal


def load_closing(path: Path) -> tuple[ClosingBalance, ...]:
    found = []
    for number, row in read_rows(path, CLOSING_COLUMNS):
        require(row, CLOSING_COLUMNS, path, number)
        balance = amount_cell(row, "balance", path, number)
        found.append(ClosingBalance(row["ledger"], row["account_code"], balance))
    return tuple(found)


def rollforward_findings(
    actuals: Sequence[LoadedFile], closing: Sequence[ClosingBalance], config: RunConfig
) -> list[PackFinding]:
    """Opening plus movements against the closing balance, for every account in either."""
    if any(loaded.blocks for loaded in actuals):
        return []  # file_read already blocks, and a half-read file would only add noise
    rolled: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    reported: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    with exact_arithmetic():
        for loaded in actuals:
            for row in loaded.rows:
                if in_run(row, config):
                    rolled[(row.ledger, row.account_code)] += row.amount
        for item in closing:
            reported[(item.ledger, item.account_code)] += item.balance
        differences = {
            key: rolled.get(key, Decimal(0)) - reported.get(key, Decimal(0))
            for key in sorted(rolled.keys() | reported.keys())
        }
    return [
        finding(
            PackCheck.ROLL_FORWARD,
            "rollforward_mismatch",
            ledger=ledger,
            account_code=code,
            period=config.reporting,
            amount=difference,
        )
        for (ledger, code), difference in differences.items()
        if difference != 0
    ]


def opening_pl_findings(
    actuals: Sequence[LoadedFile], lines: Sequence[MappingLine], chart: StandardChart
) -> list[PackFinding]:
    """P&L accounts whose opening balances do not net to zero."""
    mapped = {(line.ledger, line.account_code): line.line_code for line in lines}
    opening: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    with exact_arithmetic():
        for loaded in actuals:
            for row in loaded.rows:
                line_code = mapped.get((row.ledger, row.account_code))
                if row.period != OPENING or line_code not in chart.postable_codes:
                    continue
                if chart.line(line_code).statement is Statement.PL:
                    opening[(row.ledger, row.entity, row.account_code)] += row.amount
    return [
        finding(
            PackCheck.ROLL_FORWARD,
            "opening_on_pl",
            ledger=ledger,
            entity=entity,
            account_code=code,
            period=OPENING,
            amount=amount,
        )
        for (ledger, entity, code), amount in sorted(opening.items())
        if amount != 0
    ]


def file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def budget_lock_findings(budgets: Sequence[LoadedFile]) -> list[PackFinding]:
    return [
        finding(PackCheck.BUDGET_LOCK, "budget_changed", ledger=loaded.spec.ledger)
        for loaded in budgets
        if loaded.spec.locked_sha256 is not None
        and file_sha256(loaded.spec.file) != loaded.spec.locked_sha256
    ]


def control_findings(
    config: RunConfig,
    actuals: Sequence[LoadedFile],
    budgets: Sequence[LoadedFile],
    lines: Sequence[MappingLine],
    chart: StandardChart,
) -> list[PackFinding]:
    """Every balance control this run's files and settings ask for."""
    found = budget_lock_findings(budgets) + opening_pl_findings(actuals, lines, chart)
    if config.closing is not None:
        found += rollforward_findings(actuals, load_closing(config.closing), config)
    return found
