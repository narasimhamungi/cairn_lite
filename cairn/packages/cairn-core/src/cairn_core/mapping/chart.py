"""The Cairn Standard Chart (15 section 2.2).

Amounts are stored debit-positive everywhere. ``natural_sign`` only says which way a line
normally runs, so a report can present it and a check can flag an odd balance. A ``two_way``
line, such as exchange gains and losses, normally runs either way: it keeps a natural sign for
presentation, but a balance against it is not flagged. Totals are computed and never posted to.

The chart is package data, not a table: every company shares it, and a change is a new
``chart_id``. Only postable lines take a mapping, so only the profit and loss account and
balance sheet are here. Cash flow and KPI lines are derived, and arrive with their reports.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import (
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    localcontext,
)
from enum import StrEnum
from functools import cache
from importlib import resources
from types import MappingProxyType
from typing import Final

# v2 adds net property, plant and equipment and other non-operating items to v1.
# v3 marks the lines that normally run either way (the two_way column) and is otherwise v2.
# v4 and v5 change only the phrases. v6 changes only the phrases too: a
# director's loan or current account is one liability line, since a debit balance is now
# shown as an asset, and "current account" no longer makes it cash at bank.
STANDARD_CHART_ID: Final = "cairn_std_v6"
PACKAGED_CHART_IDS: Final = (
    "cairn_std_v1",
    "cairn_std_v2",
    "cairn_std_v3",
    "cairn_std_v4",
    "cairn_std_v5",
    STANDARD_CHART_ID,
)
_COLUMNS: Final = (
    "line_code",
    "name",
    "uk_name",
    "statement",
    "line_type",
    "natural_sign",
    "parent",
    "is_total",
    "is_postable",
)
# Charts from v3 on add a last column; earlier charts have no two-way lines.
_COLUMNS_TWO_WAY: Final = (*_COLUMNS, "two_way")
_FLAGS: Final = {"0": False, "1": True}
EXACT_DIGITS: Final = 100


class ChartError(ValueError):
    """A chart is malformed, or a line was asked for that it does not hold."""


@contextmanager
def exact_arithmetic() -> Iterator[None]:
    """Decimal arithmetic that is exact or fails, never silently rounded."""
    context = Context(prec=EXACT_DIGITS, traps=[InvalidOperation, DivisionByZero, Inexact])
    try:
        with localcontext(context):
            yield
    except DecimalException as error:
        raise ChartError(
            f"an amount needs more than {EXACT_DIGITS} digits to add exactly"
        ) from error


class Statement(StrEnum):
    PL = "PL"
    BS = "BS"


class LineType(StrEnum):
    REVENUE = "revenue"
    COGS = "cogs"
    OPEX = "opex"
    OTHER_INCOME = "other_income"
    TAX = "tax"
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    TOTAL = "total"


class Presentation(StrEnum):
    IFRS = "IFRS"
    UK = "UK"


_NORMAL_SIGN: Final[Mapping[LineType, int]] = MappingProxyType(
    {
        LineType.REVENUE: -1,
        LineType.COGS: 1,
        LineType.OPEX: 1,
        LineType.OTHER_INCOME: -1,
        LineType.TAX: 1,
        LineType.ASSET: 1,
        LineType.LIABILITY: -1,
        LineType.EQUITY: -1,
    }
)


@dataclass(frozen=True, slots=True)
class StandardLine:
    """One line of the chart."""

    code: str
    name: str
    uk_name: str | None
    statement: Statement
    line_type: LineType
    natural_sign: int
    parent: str | None
    is_total: bool
    is_postable: bool
    two_way: bool = False

    @property
    def is_contra(self) -> bool:
        """True when the line runs against its type, as accumulated depreciation does."""
        normal = _NORMAL_SIGN.get(self.line_type)
        return normal is not None and normal != self.natural_sign

    def label(self, presentation: Presentation) -> str:
        """The line's name in a presentation, falling back to the standard name."""
        if presentation is Presentation.UK and self.uk_name:
            return self.uk_name
        return self.name


@dataclass(frozen=True, slots=True)
class StandardChart:
    """A validated chart. Build one with ``parse_chart`` or ``load_standard_chart``."""

    chart_id: str
    lines: tuple[StandardLine, ...]
    postable_codes: frozenset[str]
    _index: Mapping[str, StandardLine]
    _ancestors: Mapping[str, tuple[str, ...]]

    def line(self, code: str) -> StandardLine:
        """The line with this code."""
        try:
            return self._index[code]
        except KeyError:
            raise ChartError(f"chart {self.chart_id} has no line {code}") from None

    def ancestors(self, code: str) -> tuple[str, ...]:
        """The totals above a line, from its parent up to the root."""
        self.line(code)
        return self._ancestors[code]

    def rollup(self, amounts: Mapping[str, Decimal]) -> dict[str, Decimal]:
        """Every line's amount, with totals added up from the postable lines beneath them."""
        totals = dict.fromkeys(self._index, Decimal(0))
        with exact_arithmetic():
            for code, amount in amounts.items():
                if not self.line(code).is_postable:
                    raise ChartError(f"{code} is a total and cannot hold an amount")
                totals[code] += amount
                for ancestor in self._ancestors[code]:
                    totals[ancestor] += amount
        return totals


def _flag(column: str, value: str, code: str) -> bool:
    if value not in _FLAGS:
        raise ChartError(f"line {code}: {column} must be 0 or 1")
    return _FLAGS[value]


def _enum[E: StrEnum](kind: type[E], column: str, value: str, code: str) -> E:
    try:
        return kind(value)
    except ValueError:
        raise ChartError(f"line {code}: unknown {column}") from None


def _parse_row(row: list[str], width: int) -> StandardLine:
    if len(row) != width:
        raise ChartError(f"expected {width} columns, found {len(row)}: {row[0]}")
    code, name, uk_name, statement, line_type, sign, parent, is_total, is_postable = row[:9]
    two_way = row[9] if width == len(_COLUMNS_TWO_WAY) else "0"
    if not code:
        raise ChartError("a row has no line_code")
    if sign not in {"1", "-1"}:
        raise ChartError(f"line {code}: natural_sign must be 1 or -1")
    line = StandardLine(
        code=code,
        name=name,
        uk_name=uk_name or None,
        statement=_enum(Statement, "statement", statement, code),
        line_type=_enum(LineType, "line_type", line_type, code),
        natural_sign=int(sign),
        parent=parent or None,
        is_total=_flag("is_total", is_total, code),
        is_postable=_flag("is_postable", is_postable, code),
        two_way=_flag("two_way", two_way, code),
    )
    if line.is_total is line.is_postable:
        raise ChartError(f"line {code}: must be either a total or postable, not both or neither")
    if line.two_way and line.is_total:
        raise ChartError(f"line {code}: a total cannot be two-way")
    return line


def _check_parent(line: StandardLine, index: Mapping[str, StandardLine]) -> None:
    if line.parent is None:
        return
    parent = index.get(line.parent)
    if parent is None:
        raise ChartError(f"line {line.code}: parent {line.parent} does not exist")
    if parent.statement is not line.statement:
        raise ChartError(f"line {line.code}: statement differs from parent {line.parent}")
    if not parent.is_total:
        raise ChartError(f"line {line.code}: parent {line.parent} is not a total")


def _walk_up(code: str, index: Mapping[str, StandardLine]) -> tuple[str, ...]:
    path: list[str] = []
    parent = index[code].parent
    while parent is not None:
        if parent == code or parent in path:
            raise ChartError(f"line {code}: parent chain has a cycle")
        path.append(parent)
        parent = index[parent].parent
    return tuple(path)


def parse_chart(chart_id: str, text: str) -> StandardChart:
    """Read a chart from CSV text and check its structure."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or tuple(rows[0]) not in (_COLUMNS, _COLUMNS_TWO_WAY):
        raise ChartError("the chart has the wrong header")
    width = len(rows[0])
    lines = tuple(_parse_row(row, width) for row in rows[1:] if row)
    if not lines:
        raise ChartError("the chart has no lines")
    index: dict[str, StandardLine] = {}
    for line in lines:
        if line.code in index:
            raise ChartError(f"duplicate line {line.code}")
        index[line.code] = line
    for line in lines:
        _check_parent(line, index)
    ancestors = {line.code: _walk_up(line.code, index) for line in lines}
    parents = {line.parent for line in lines}
    for line in lines:
        if line.is_total and line.code not in parents:
            raise ChartError(f"total {line.code} has no children")
    return StandardChart(
        chart_id=chart_id,
        lines=lines,
        postable_codes=frozenset(line.code for line in lines if line.is_postable),
        _index=MappingProxyType(index),
        _ancestors=MappingProxyType(ancestors),
    )


def _read_data(name: str) -> str:
    return resources.files(__package__).joinpath("charts", name).read_text(encoding="utf-8")


@cache
def load_standard_chart(chart_id: str = STANDARD_CHART_ID) -> StandardChart:
    """A packaged Cairn Standard Chart: the current one, or an earlier one by its id."""
    if chart_id not in PACKAGED_CHART_IDS:
        raise ChartError(f"no packaged chart {chart_id}")
    return parse_chart(chart_id, _read_data(f"{chart_id}.csv"))
