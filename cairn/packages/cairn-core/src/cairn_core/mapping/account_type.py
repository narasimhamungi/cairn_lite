"""What a ledger's own account type says about where an account can go.

Many exports carry a type next to each account: the statement ("Balance Sheet", "Profit and
Loss"), the class ("Assets", "Expenses", "Current Liability") or both. The type is read as
whole words, and each word it recognises narrows the postable lines an account may use:

- a statement word keeps that statement's lines;
- asset, liability and equity words keep lines of that kind, and "current", "non-current",
  "long-term" or "fixed" choose current or non-current assets and liabilities;
- income words (revenue, sales, income) keep revenue and other income lines;
- expense words (expense, cost, overhead) keep cost, expense, tax and other income lines.
  Other income lines are kept on both sides because they hold net gains and losses;
- "cost of sales" and its kin keep cost of sales lines only.

Some words make a type a balance sheet account whatever else it says: "Prepaid Expenses",
"Unearned Revenue", "Income Tax Payable" and "Profit and Loss Reserve" are not P&L types.
"Current portion" and "current maturities" are current even of long-term debt. Several kinds in
one type are joined ("Liabilities and Owners Equity"), but kinds from both statements with no
statement named ("Capital Expenditure") say nothing.

A type with no word Cairn recognises, or with words that leave no line, says nothing and
constrains nothing. It never picks a line on its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from cairn_core.mapping.chart import LineType, StandardChart, Statement
from cairn_core.mapping.template import words

_STATEMENT_PHRASES: Final = (
    (("profit", "and", "loss"), Statement.PL),
    (("profit", "loss"), Statement.PL),
    (("income", "statement"), Statement.PL),
    (("statement", "of", "operations"), Statement.PL),
    (("comprehensive", "income"), Statement.PL),
    (("net", "income"), Statement.PL),
    (("p", "l"), Statement.PL),
    (("pl",), Statement.PL),
    (("pnl",), Statement.PL),
    (("balance", "sheet"), Statement.BS),
    (("financial", "position"), Statement.BS),
    (("bs",), Statement.BS),
)
_KINDS: Final[dict[str, frozenset[LineType]]] = {
    "asset": frozenset({LineType.ASSET}),
    "liability": frozenset({LineType.LIABILITY}),
    "equity": frozenset({LineType.EQUITY}),
    "income": frozenset({LineType.REVENUE, LineType.OTHER_INCOME}),
    "expense": frozenset({LineType.COGS, LineType.OPEX, LineType.TAX, LineType.OTHER_INCOME}),
    "cogs": frozenset({LineType.COGS}),
}
_BALANCE_SHEET_KINDS: Final = frozenset({"asset", "liability", "equity"})
_KIND_WORDS: Final = {
    "asset": "asset",
    "assets": "asset",
    "liability": "liability",
    "liabilities": "liability",
    "creditors": "liability",
    "debt": "liability",
    "equity": "equity",
    "capital": "equity",
    "reserve": "equity",
    "reserves": "equity",
    "revenue": "income",
    "revenues": "income",
    "income": "income",
    "sales": "income",
    "turnover": "income",
    "expense": "expense",
    "expenses": "expense",
    "expenditure": "expense",
    "cost": "expense",
    "costs": "expense",
    "overhead": "expense",
    "overheads": "expense",
    "cogs": "cogs",
}
# Removed whole before single words are read, so "cost of sales" is not also read as sales.
_COST_OF_SALES: Final = (
    ("cost", "of", "goods", "sold"),
    ("cost", "of", "goods"),
    ("cost", "of", "sales"),
    ("cost", "of", "revenue"),
    ("cost", "of", "revenues"),
    ("direct", "costs"),
)
# Words that make a type a balance sheet account whatever else it says: "Prepaid Expenses",
# "Unearned Revenue", "Income Tax Payable", "Profit and Loss Reserve".
_BALANCE_SHEET_WORDS: Final = frozenset(
    {
        "prepaid",
        "prepayment",
        "prepayments",
        "accrued",
        "accrual",
        "accruals",
        "deferred",
        "unearned",
        "payable",
        "payables",
        "receivable",
        "receivables",
        "reserve",
        "retained",
    }
)
_NON_CURRENT: Final = (("non", "current"), ("noncurrent",), ("long", "term"), ("fixed",))
# "Current portion of long-term debt" and "current maturities" are current.
_CURRENT_PART: Final = frozenset({"portion", "maturities", "maturity"})
# The chart's current and non-current totals for assets and liabilities.
_CURRENT_TOTALS: Final = {True: ("BS.CA", "BS.CL"), False: ("BS.NCA", "BS.NCL")}


def _remove(tokens: list[str], phrase: tuple[str, ...]) -> bool:
    """Drop the first run of ``phrase`` from ``tokens``; whether it was there."""
    for start in range(len(tokens) - len(phrase) + 1):
        if tuple(tokens[start : start + len(phrase)]) == phrase:
            del tokens[start : start + len(phrase)]
            return True
    return False


def _currency(tokens: list[str]) -> bool | None:
    """True for current, False for non-current, None when the type does not say or both."""
    if "current" in tokens and _CURRENT_PART & set(tokens):
        return True
    non_current = [_remove(tokens, phrase) for phrase in _NON_CURRENT]
    current = "current" in tokens
    if any(non_current):
        return None if current else False
    return True if current else None


def _kinds(tokens: list[str]) -> set[str]:
    kinds = {"cogs" for phrase in _COST_OF_SALES if _remove(tokens, phrase)}
    return kinds | {_KIND_WORDS[token] for token in tokens if token in _KIND_WORDS}


def _keep(chart: StandardChart, line_code: str, kinds: Iterable[str], current: bool | None) -> bool:
    line = chart.line(line_code)
    types = frozenset(t for kind in kinds for t in _KINDS[kind])
    if types and line.line_type not in types:
        return False
    if current is None or line.line_type not in (LineType.ASSET, LineType.LIABILITY):
        return True
    above = chart.ancestors(line_code)
    return any(code in above for code in _CURRENT_TOTALS[current])


def type_lines(chart: StandardChart, text: str) -> frozenset[str] | None:
    """The postable lines an account of this type may use, or None when the type says nothing."""
    tokens = list(words(text))
    statements = {statement for phrase, statement in _STATEMENT_PHRASES if _remove(tokens, phrase)}
    current = _currency(tokens)
    kinds = _kinds(tokens)
    if _BALANCE_SHEET_WORDS & set(tokens):
        statements, kinds = {Statement.BS}, kinds & _BALANCE_SHEET_KINDS
    if not statements and not kinds:
        return None
    if not statements and kinds & _BALANCE_SHEET_KINDS and kinds - _BALANCE_SHEET_KINDS:
        return None  # "Capital Expenditure": words from both statements say nothing reliable
    lines = frozenset(
        code
        for code in chart.postable_codes
        if (not statements or chart.line(code).statement in statements)
        and _keep(chart, code, kinds, current)
    )
    return lines or None
