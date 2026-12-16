"""Reading the trial balance and budget files a run names.

A file is read through the same adapters and column discovery as an upload. A column's role
comes from the run file first, then from discovery when discovery is confident. Every amount
is read exactly or reported with its row and column; nothing is silently zeroed. Messages are
fixed text, so no cell value or account name reaches a finding.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from hashlib import sha256
from typing import Final

from cairn_adapters.contract import DatasetProfile, FileSourceProfile, SourceAdapter
from cairn_adapters.registry import adapter_for
from cairn_core.analysis.amounts import AmountError, parse_amount, parse_month
from cairn_core.analysis.config import OPENING, FileSpec
from cairn_core.data.discovery import (
    ColumnRole,
    DatasetKind,
    StructureSuggestion,
    TableLayout,
    suggest_structure,
)

CONFIDENT: Final = 0.80
_ROLES_READ: Final = frozenset(
    {
        ColumnRole.ACCOUNT_CODE,
        ColumnRole.ACCOUNT_NAME,
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
        ColumnRole.AMOUNT,
        ColumnRole.PERIOD,
    }
)
_DEBIT_CREDIT: Final = frozenset({ColumnRole.DEBIT, ColumnRole.CREDIT})
_MESSAGES: Final = {
    "file_refused": "Cairn could not read this file.",
    "role_unconfirmed": "No column was confirmed for a required role. Name it in run.toml.",
    "bad_amount": "This cell is not an amount.",
    "bad_period": "This period is not a month Cairn can read.",
    "missing_code": "This row has an amount but no account code.",
}


@dataclass(frozen=True, slots=True)
class SourceRow:
    """One amount for one account in one period, debit positive."""

    ledger: str
    entity: str
    period: str
    account_code: str
    account_name: str = field(repr=False)
    amount: Decimal
    account_type: str = field(default="", repr=False)
    account_group: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class InputIssue:
    code: str
    blocks: bool
    message: str
    row: int | None = None
    column: str | None = None


@dataclass(frozen=True, slots=True)
class LoadedFile:
    spec: FileSpec
    kind: DatasetKind
    layout: TableLayout
    rows: tuple[SourceRow, ...]
    issues: tuple[InputIssue, ...]
    row_count: int
    debit_total: Decimal
    # Each role read and the column that filled it, so the next run can tell whether the file
    # is still laid out the same way. Months-across columns are left out: they move
    # on every year.
    roles: tuple[tuple[str, str], ...] = ()

    @property
    def blocks(self) -> bool:
        return any(issue.blocks for issue in self.issues)

    @property
    def layout_fingerprint(self) -> str:
        """A short hash of the file's kind, layout and role columns."""
        parts = [self.kind.value, self.layout.value, *(f"{r}={c}" for r, c in self.roles)]
        return sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _issue(code: str, row: int | None = None, column: str | None = None) -> InputIssue:
    return InputIssue(code, True, _MESSAGES[code], row, column)


def _refused(spec: FileSpec, code: str = "file_refused", column: str | None = None) -> LoadedFile:
    return LoadedFile(
        spec,
        DatasetKind.UNKNOWN,
        TableLayout.LONG,
        (),
        (_issue(code, column=column),),
        0,
        Decimal(0),
    )


@dataclass(frozen=True, slots=True)
class _Plan:
    """Which column position fills each role, and the month of each months-across column."""

    roles: Mapping[ColumnRole, int]
    months: tuple[tuple[int, str], ...]


def _discovered(suggestion: StructureSuggestion) -> dict[ColumnRole, int]:
    found: dict[ColumnRole, int] = {}
    for column in suggestion.columns:
        if column.role in _ROLES_READ and column.confidence >= CONFIDENT:
            found.setdefault(column.role, column.position)
    return found


def _plan(
    spec: FileSpec, profile: DatasetProfile, suggestion: StructureSuggestion
) -> _Plan | InputIssue:
    names = [column.name for column in profile.columns]
    roles = _discovered(suggestion)
    overrides: dict[ColumnRole, int] = {}
    for role_name, column_name in spec.columns.items():
        if column_name not in names:
            return _issue("role_unconfirmed", column=column_name)
        overrides[ColumnRole(role_name)] = names.index(column_name)
    # A signed amount named in the run file replaces discovered debit and credit, and the
    # other way round, so the two ways of giving an amount are never mixed.
    if ColumnRole.AMOUNT in overrides:
        roles = {role: at for role, at in roles.items() if role not in _DEBIT_CREDIT}
    if _DEBIT_CREDIT & overrides.keys():
        roles.pop(ColumnRole.AMOUNT, None)
    taken = set(overrides.values())
    roles = {role: at for role, at in roles.items() if at not in taken} | overrides
    months = tuple(
        (column.position, parse_month(names[column.position]) or "")
        for column in suggestion.columns
        if column.role is ColumnRole.PERIOD_AMOUNT and column.position not in taken
    )
    across = suggestion.layout is TableLayout.MONTHS_ACROSS and bool(months)
    for position, month in months if across else ():
        if not month:
            return _issue("bad_period", column=names[position])
    has_amount = ColumnRole.AMOUNT in roles or {ColumnRole.DEBIT, ColumnRole.CREDIT} <= roles.keys()
    needed = [ColumnRole.ACCOUNT_CODE, ColumnRole.ACCOUNT_NAME]
    if not across:
        needed.append(ColumnRole.PERIOD)
    if not (has_amount or across) or any(role not in roles for role in needed):
        return _issue("role_unconfirmed")
    return _Plan(roles, months if across else ())


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _period(value: object) -> str | None:
    if isinstance(value, date):
        return f"{value.year:04d}-{value.month:02d}"
    text = _text(value)
    if text.upper() == OPENING:
        return OPENING
    return parse_month(text)


@dataclass(slots=True)
class _Reader:
    spec: FileSpec
    names: Sequence[str]
    plan: _Plan
    rows: list[SourceRow] = field(default_factory=list)
    issues: list[InputIssue] = field(default_factory=list)

    def _cell(self, row: Sequence[object], role: ColumnRole) -> object:
        position = self.plan.roles.get(role)
        return None if position is None or position >= len(row) else row[position]

    def _amount(self, row: Sequence[object], position: int, line: int) -> Decimal | None:
        try:
            return parse_amount(row[position] if position < len(row) else None)
        except AmountError:
            self.issues.append(_issue("bad_amount", line, self.names[position]))
            raise

    def _long_amount(self, row: Sequence[object], line: int) -> Decimal | None:
        roles = self.plan.roles
        if ColumnRole.AMOUNT in roles:
            return self._amount(row, roles[ColumnRole.AMOUNT], line)
        debit = self._amount(row, roles[ColumnRole.DEBIT], line)
        credit = self._amount(row, roles[ColumnRole.CREDIT], line)
        if debit is None and credit is None:
            return None
        return (debit or Decimal(0)) - (credit or Decimal(0))

    def _amounts(self, row: Sequence[object], line: int) -> Iterator[tuple[str, Decimal]]:
        if self.plan.months:
            for position, month in self.plan.months:
                amount = self._amount(row, position, line)
                if amount is not None:
                    yield month, amount
            return
        amount = self._long_amount(row, line)
        if amount is None:
            return
        period = _period(self._cell(row, ColumnRole.PERIOD))
        if period is None:
            column = self.names[self.plan.roles[ColumnRole.PERIOD]]
            self.issues.append(_issue("bad_period", line, column))
            return
        yield period, amount

    def read(self, row: Sequence[object], line: int) -> None:
        if all(_text(value) == "" for value in row):
            return
        code = _text(self._cell(row, ColumnRole.ACCOUNT_CODE))
        name = _text(self._cell(row, ColumnRole.ACCOUNT_NAME))
        try:
            amounts = list(self._amounts(row, line))
        except AmountError:
            return
        if not code:
            if any(amount != 0 for _period, amount in amounts):
                self.issues.append(_issue("missing_code", line))
            return
        kind = _text(self._cell(row, ColumnRole.ACCOUNT_TYPE))
        group = _text(self._cell(row, ColumnRole.ACCOUNT_GROUP))
        self.rows.extend(
            SourceRow(self.spec.ledger, self.spec.entity, period, code, name, amount, kind, group)
            for period, amount in amounts
        )


def _dataset(spec: FileSpec, datasets: Sequence[DatasetProfile]) -> DatasetProfile | None:
    if spec.sheet is None:
        return datasets[0] if datasets else None
    return next((dataset for dataset in datasets if dataset.name == spec.sheet), None)


def _read(spec: FileSpec, adapter: SourceAdapter, cfg: FileSourceProfile) -> LoadedFile:
    profile = adapter.discover(cfg)
    dataset = None if profile.blocked else _dataset(spec, profile.datasets)
    if dataset is None:
        return _refused(spec)
    suggestion = suggest_structure(dataset, spec.file.name)
    plan = _plan(spec, dataset, suggestion)
    if isinstance(plan, InputIssue):
        return LoadedFile(
            spec, suggestion.kind, suggestion.layout, (), (plan,), dataset.row_count, Decimal(0)
        )
    reader = _Reader(spec, [column.name for column in dataset.columns], plan)
    for batch in adapter.extract(cfg, dataset.name):
        for index, row in enumerate(batch.rows):
            reader.read(row, dataset.header_row + 1 + batch.start_row + index)
    layout = TableLayout.MONTHS_ACROSS if plan.months else TableLayout.LONG
    names = [column.name for column in dataset.columns]
    roles = tuple(sorted((role.value, names[at]) for role, at in plan.roles.items()))
    return LoadedFile(
        spec,
        suggestion.kind,
        layout,
        tuple(reader.rows),
        tuple(reader.issues),
        dataset.row_count,
        sum((row.amount for row in reader.rows if row.amount > 0), Decimal(0)),
        roles,
    )


def load_file(spec: FileSpec) -> LoadedFile:
    """Read one file into debit-positive rows, with every problem as an issue."""
    cfg = FileSourceProfile(spec.file)
    try:
        return _read(spec, adapter_for(cfg), cfg)
    except (ValueError, OSError):
        return _refused(spec)
