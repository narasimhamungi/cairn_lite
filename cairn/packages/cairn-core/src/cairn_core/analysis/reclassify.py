"""Balances that run the wrong way for their line, shown on the other side.

A liability account with a debit balance at the balance sheet date is an asset, as with
corporation tax paid on account and now recoverable, and an asset account with a credit
balance is a liability, as with a bank account that is overdrawn. Statutory accounts show
them that way, and so does Cairn's balance sheet. Each account is judged on its own
balance, so one supplier in debit is not netted against the others.

Only the lines in ``WRONG_WAY`` move, each to one fixed line. A line with no clear opposite,
such as borrowings or provisions, stays where it is mapped and keeps the natural sign
warning. Adjustments never move: they change a line, not an account's balance. The mapping
is not changed; this is how the balance sheet presents the mapped figures.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Final

from cairn_core.analysis.config import ADJUSTMENT_LEDGER
from cairn_core.analysis.inputs import SourceRow
from cairn_core.mapping.chart import StandardChart, Statement, exact_arithmetic

WRONG_WAY: Final[Mapping[str, str]] = MappingProxyType(
    {
        # Liabilities in debit.
        "BS.CL.PAYABLES": "BS.CA.OTHER_RECEIVABLES",
        "BS.CL.ACCRUALS": "BS.CA.PREPAYMENTS",
        "BS.CL.DEFERRED_INCOME": "BS.CA.ACCRUED_INCOME",
        "BS.CL.VAT": "BS.CA.TAX_RECEIVABLE",
        "BS.CL.PAYROLL_TAX": "BS.CA.TAX_RECEIVABLE",
        "BS.CL.CORPORATION_TAX": "BS.CA.TAX_RECEIVABLE",
        "BS.CL.PAYROLL": "BS.CA.OTHER_RECEIVABLES",
        "BS.CL.PENSION": "BS.CA.OTHER_RECEIVABLES",
        "BS.CL.OVERDRAFT": "BS.CA.BANK",
        "BS.CL.DIRECTOR_LOANS": "BS.CA.DIRECTOR_LOANS",
        "BS.CL.OTHER": "BS.CA.OTHER_RECEIVABLES",
        "BS.NCL.DEFERRED_TAX": "BS.NCA.DEFERRED_TAX",
        # Assets in credit.
        "BS.CA.RECEIVABLES": "BS.CL.OTHER",
        "BS.CA.PREPAYMENTS": "BS.CL.ACCRUALS",
        "BS.CA.ACCRUED_INCOME": "BS.CL.DEFERRED_INCOME",
        "BS.CA.OTHER_RECEIVABLES": "BS.CL.OTHER",
        "BS.CA.DIRECTOR_LOANS": "BS.CL.DIRECTOR_LOANS",
        "BS.CA.BANK": "BS.CL.OVERDRAFT",
        "BS.NCA.DEFERRED_TAX": "BS.NCL.DEFERRED_TAX",
    }
)

Account = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Reclassification:
    """One account the balance sheet shows on another line. The amount is debit positive."""

    ledger: str
    account_code: str
    line_code: str
    shown_as: str
    amount: Decimal


def _balances(rows: Iterable[SourceRow]) -> dict[Account, Decimal]:
    balances: dict[Account, Decimal] = defaultdict(Decimal)
    with exact_arithmetic():
        for row in rows:
            if row.ledger != ADJUSTMENT_LEDGER:
                balances[(row.ledger, row.account_code)] += row.amount
    return balances


def _opposite(line_code: str, balance: Decimal, chart: StandardChart) -> str | None:
    shown_as = WRONG_WAY.get(line_code)
    if shown_as is None or shown_as not in chart.postable_codes or balance == 0:
        return None
    line = chart.line(line_code)
    if line.statement is not Statement.BS or (balance > 0) == (line.natural_sign > 0):
        return None
    return shown_as


def reclassifications(
    rows: Iterable[SourceRow], mapped: Mapping[Account, str], chart: StandardChart
) -> tuple[Reclassification, ...]:
    """Every account whose balance over ``rows`` runs the wrong way for a ``WRONG_WAY`` line."""
    moved = []
    for (ledger, code), balance in sorted(_balances(rows).items()):
        line_code = mapped.get((ledger, code))
        shown_as = None if line_code is None else _opposite(line_code, balance, chart)
        if line_code is not None and shown_as is not None:
            moved.append(Reclassification(ledger, code, line_code, shown_as, balance))
    return tuple(moved)


def presented(
    mapped: Mapping[Account, str], moved: Iterable[Reclassification]
) -> dict[Account, str]:
    """The mapping with each moved account pointed at the line the balance sheet shows."""
    lines = dict(mapped)
    for item in moved:
        lines[(item.ledger, item.account_code)] = item.shown_as
    return lines
