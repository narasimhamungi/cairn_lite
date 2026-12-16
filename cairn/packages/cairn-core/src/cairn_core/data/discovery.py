"""Suggest what a dataset is and what each column means. Rules only, no AI (21 section 4.2).

Everything here is a suggestion that a person confirms (07 section 4). It reads column names and
types, never cell values, so it cannot use the strongest evidence for a trial balance, that debits
equal credits. That check belongs to the validation packs. It reads English names only.

Confidence is a fixed rule tier, not a measured probability. The tiers only decide which band of
07 section 5 a suggestion falls in, and rules stay below the auto-accept band by design.

A profile's names come from the file and can hold personal data, so reasons and findings are fixed
text and positions. They are safe to log. The suggested roles are too.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from cairn_adapters.contract import ColumnProfile, DatasetProfile, FileIssue, Severity

AUTO_ACCEPT_CONFIDENCE = 0.98

_SPECIFIC = 0.95  # A name that means one thing, with values that fit it.
_GENERIC = 0.80  # A name that is usually right, such as "Code". Lowest pre-selected band.
_WEAK = 0.60  # Offered, not pre-selected: the person picks.
_NONE = 0.0


class DatasetKind(StrEnum):
    TRIAL_BALANCE = "trial_balance"
    BUDGET = "budget"
    GENERAL_LEDGER = "general_ledger"
    UNKNOWN = "unknown"


class ColumnRole(StrEnum):
    ACCOUNT_CODE = "account_code"
    ACCOUNT_NAME = "account_name"
    # The ledger's own account type and group heading. Named in a run file, never discovered.
    ACCOUNT_TYPE = "account_type"
    ACCOUNT_GROUP = "account_group"
    DEBIT = "debit"
    CREDIT = "credit"
    AMOUNT = "amount"
    OPENING_BALANCE = "opening_balance"
    CLOSING_BALANCE = "closing_balance"
    MOVEMENT = "movement"
    PERIOD = "period"
    YEAR = "year"
    PERIOD_AMOUNT = "period_amount"
    TOTAL = "total"
    COST_CENTRE = "cost_centre"
    TRANSACTION_DETAIL = "transaction_detail"
    UNASSIGNED = "unassigned"


class TableLayout(StrEnum):
    LONG = "long"
    MONTHS_ACROSS = "months_across"


class AmountBasis(StrEnum):
    """Whether amounts are for the period or running totals (AR-22). Always confirmed."""

    PERIODIC = "periodic"
    YTD_CUMULATIVE = "ytd_cumulative"
    MIXED = "mixed"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class RoleSuggestion:
    position: int
    role: ColumnRole
    confidence: float
    reason: str
    amount_basis: AmountBasis = AmountBasis.UNKNOWN


@dataclass(frozen=True)
class StructureSuggestion:
    kind: DatasetKind
    confidence: float
    reason: str
    layout: TableLayout
    amount_basis: AmountBasis
    columns: tuple[RoleSuggestion, ...]
    issues: tuple[FileIssue, ...]


_NUMERIC_TYPES = frozenset({"number", "number_ambiguous", "number_comma_decimal"})
_TEXT_OR_NUMBER = _NUMERIC_TYPES | {"text"}
_DATE_TYPES = frozenset({"date_iso", "date_dmy", "date_mdy", "date_ambiguous"})
_NUMERIC_OR_EMPTY = _NUMERIC_TYPES | {"empty"}

_FITTING_TYPES: dict[ColumnRole, frozenset[str]] = {
    ColumnRole.ACCOUNT_CODE: _TEXT_OR_NUMBER,
    ColumnRole.ACCOUNT_NAME: frozenset({"text"}),
    ColumnRole.DEBIT: _NUMERIC_TYPES,
    ColumnRole.CREDIT: _NUMERIC_TYPES,
    ColumnRole.AMOUNT: _NUMERIC_TYPES,
    ColumnRole.OPENING_BALANCE: _NUMERIC_TYPES,
    ColumnRole.CLOSING_BALANCE: _NUMERIC_TYPES,
    ColumnRole.MOVEMENT: _NUMERIC_TYPES,
    ColumnRole.PERIOD: _TEXT_OR_NUMBER | _DATE_TYPES,
    ColumnRole.YEAR: _TEXT_OR_NUMBER,
    # A year-to-date export has empty columns for the months still to come.
    ColumnRole.PERIOD_AMOUNT: _NUMERIC_OR_EMPTY,
    ColumnRole.TOTAL: _NUMERIC_OR_EMPTY,
    ColumnRole.COST_CENTRE: _TEXT_OR_NUMBER,
    ColumnRole.TRANSACTION_DETAIL: _TEXT_OR_NUMBER | _DATE_TYPES,
}
_AMOUNT_ROLES = frozenset(
    {
        ColumnRole.DEBIT,
        ColumnRole.CREDIT,
        ColumnRole.AMOUNT,
        ColumnRole.CLOSING_BALANCE,
        ColumnRole.MOVEMENT,
        ColumnRole.PERIOD_AMOUNT,
    }
)
_ACCOUNT_ROLES = frozenset({ColumnRole.ACCOUNT_CODE, ColumnRole.ACCOUNT_NAME})
_BALANCE_CHANGE_ROLES = frozenset({ColumnRole.CLOSING_BALANCE, ColumnRole.MOVEMENT})
# Many columns can hold these at once, so two of them are not competing for one role.
_ROLES_THAT_REPEAT = frozenset(
    {
        ColumnRole.UNASSIGNED,
        ColumnRole.PERIOD_AMOUNT,
        ColumnRole.TOTAL,
        ColumnRole.TRANSACTION_DETAIL,
    }
)

# --- Reading a column name ---------------------------------------------------------------------

_UNITS = frozenset({"gbp", "usd", "eur", "inr", "aud", "cad"})
_PLAN_WORDS = frozenset({"budget", "budgeted", "bud", "plan", "planned", "forecast", "fcst"})
_ACTUAL_WORDS = frozenset({"actual", "actuals"})
_CUMULATIVE_WORDS = frozenset({"ytd", "cumulative", "cum"})
_PERIODIC_WORDS = frozenset({"mtd", "ptd"})
_VARIANCE_WORDS = frozenset({"variance", "var", "diff", "difference"})
_BASIS_PHRASES = (("year to date", "ytd"), ("this period", "mtd"), ("current period", "mtd"))


def _measures(role: ColumnRole, tier: float, *names: str) -> dict[str, tuple[ColumnRole, float]]:
    return dict.fromkeys(names, (role, tier))


_MEASURE_NAMES = {
    **_measures(
        ColumnRole.DEBIT,
        _SPECIFIC,
        "debit",
        "debits",
        "dr",
        "debit amount",
        "dr amount",
        "debit balance",
        "debit value",
    ),
    **_measures(
        ColumnRole.CREDIT,
        _SPECIFIC,
        "credit",
        "credits",
        "cr",
        "credit amount",
        "cr amount",
        "credit balance",
        "credit value",
    ),
    **_measures(ColumnRole.AMOUNT, _SPECIFIC, "amount", "net amount"),
    **_measures(ColumnRole.AMOUNT, _GENERIC, "value", "net", "net value", "balance", "net balance"),
    **_measures(
        ColumnRole.OPENING_BALANCE,
        _SPECIFIC,
        "opening",
        "opening balance",
        "opening bal",
        "b f",
        "brought forward",
    ),
    **_measures(
        ColumnRole.CLOSING_BALANCE,
        _SPECIFIC,
        "closing",
        "closing balance",
        "closing bal",
        "c f",
        "carried forward",
    ),
    **_measures(
        ColumnRole.MOVEMENT,
        _SPECIFIC,
        "movement",
        "movements",
        "mvmt",
        "net movement",
        "period movement",
    ),
    **_measures(
        ColumnRole.TOTAL,
        _SPECIFIC,
        "total",
        "grand total",
        "fy total",
        "year total",
        "total year",
        "full year",
        "annual",
        "annual total",
    ),
}
_BASIS_OF_ROLE = {
    ColumnRole.CLOSING_BALANCE: AmountBasis.YTD_CUMULATIVE,
    ColumnRole.MOVEMENT: AmountBasis.PERIODIC,
}

_IDENTITY_NAMES = {
    **_measures(
        ColumnRole.ACCOUNT_CODE,
        _SPECIFIC,
        "account code",
        "account no",
        "account number",
        "acc code",
        "acc no",
        "ac code",
        "ac no",
        "a c code",
        "a c no",
        "acct code",
        "acct no",
        "acct number",
        "gl code",
        "gl account",
        "gl account code",
        "ledger code",
        "nominal",
        "nominal code",
        "nominal account",
        "n c",
    ),
    **_measures(ColumnRole.ACCOUNT_CODE, _GENERIC, "code"),
    **_measures(
        ColumnRole.ACCOUNT_NAME,
        _SPECIFIC,
        "account name",
        "account description",
        "account title",
        "acc name",
        "acct name",
        "nominal name",
        "nominal description",
        "gl name",
        "gl description",
        "ledger name",
    ),
    **_measures(ColumnRole.ACCOUNT_NAME, _GENERIC, "name", "description", "details"),
    **_measures(
        ColumnRole.PERIOD,
        _SPECIFIC,
        "period",
        "month",
        "date",
        "period end",
        "period end date",
        "period ending",
        "period name",
        "period no",
        "period number",
        "posting period",
        "fiscal period",
        "financial period",
        "accounting period",
        "month end",
        "month ending",
        "month name",
    ),
    **_measures(ColumnRole.YEAR, _SPECIFIC, "year", "fiscal year", "financial year"),
    **_measures(
        ColumnRole.COST_CENTRE,
        _SPECIFIC,
        "cost centre",
        "cost center",
        "cost centre code",
        "cost center code",
        "cc",
        "department",
        "department code",
        "dept",
        "dept code",
    ),
    **_measures(
        ColumnRole.TRANSACTION_DETAIL,
        _SPECIFIC,
        "reference",
        "ref",
        "ref no",
        "journal",
        "journal no",
        "journal id",
        "je",
        "voucher",
        "voucher no",
        "transaction",
        "transaction id",
        "transaction no",
        "trans no",
        "document no",
        "doc no",
        "narrative",
        "memo",
        "transaction date",
        "posting date",
        "posted date",
        "journal date",
        "entry date",
    ),
}
# Could be the code or the name. Decided by what the other columns are.
_EITHER_ACCOUNT_NAMES = frozenset({"account", "accounts", "acct", "ac", "a c"})
_UNNAMED_COLUMN = re.compile(r"^column \d+$")

_MONTH_NAMES = frozenset(
    [
        "jan",
        "january",
        "feb",
        "february",
        "mar",
        "march",
        "apr",
        "april",
        "may",
        "jun",
        "june",
        "jul",
        "july",
        "aug",
        "august",
        "sep",
        "sept",
        "september",
        "oct",
        "october",
        "nov",
        "november",
        "dec",
        "december",
    ]
)
_NAMED_MONTH = re.compile(r"^(?:fy ?\d{2,4} )?([a-z]{3,9}) ?(?:\d{2}|\d{4})?$")
_YEAR_THEN_NAMED_MONTH = re.compile(r"^(?:\d{2}|\d{4}) ([a-z]{3,9})$")
# Twenty-something years only, so that a six-digit account code is not read as a month.
_YEAR_THEN_MONTH = re.compile(r"^20\d{2} (\d{1,2})$|^20\d{2}(\d{2})$")
_MONTH_THEN_YEAR = re.compile(r"^(\d{1,2}) 20\d{2}$")
_ISO_DAY = re.compile(r"^20\d{2} (\d{2}) \d{2}(?: 00 00 00)?$")
_SHORT_DAY = re.compile(r"^(\d{1,2}) (\d{1,2}) \d{4}$")
_FISCAL_PERIOD = re.compile(r"^(?:p|period) ?(\d{1,2})$")
_NUMBERED_MONTH = re.compile(r"^(?:m|month) ?(\d{1,2})$")
_LAST_FISCAL_PERIOD = 13  # Many ledgers have a thirteenth period for year-end adjustments.
_LAST_MONTH = 12
_LAST_DAY = 31


def _in_range(text: str, last: int) -> bool:
    return 1 <= int(text) <= last


def _is_month_column(name: str) -> bool:
    for pattern in (_NAMED_MONTH, _YEAR_THEN_NAMED_MONTH):
        found = pattern.match(name)
        if found and found.group(1) in _MONTH_NAMES:
            return True
    for pattern in (_YEAR_THEN_MONTH, _MONTH_THEN_YEAR, _ISO_DAY, _NUMBERED_MONTH):
        found = pattern.match(name)
        if found:
            return _in_range(next(g for g in found.groups() if g), _LAST_MONTH)
    found = _FISCAL_PERIOD.match(name)
    if found:
        return _in_range(found.group(1), _LAST_FISCAL_PERIOD)
    found = _SHORT_DAY.match(name)
    if found:
        first, second = found.groups()
        return (
            min(int(first), int(second)) >= 1
            and max(int(first), int(second)) <= _LAST_DAY
            and min(int(first), int(second)) <= _LAST_MONTH
        )
    return False


def _normalise(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


@dataclass(frozen=True)
class _Reading:
    """What a column's name says, before looking at the other columns."""

    role: ColumnRole = ColumnRole.UNASSIGNED
    tier: float = _NONE
    basis: AmountBasis = AmountBasis.UNKNOWN
    plan: bool = False
    actual: bool = False
    either_account: bool = False
    unnamed: bool = False
    variance: bool = False
    row_date: bool = False


def _basis_from_words(words: set[str]) -> AmountBasis:
    cumulative = bool(words & _CUMULATIVE_WORDS)
    periodic = bool(words & _PERIODIC_WORDS)
    if cumulative and periodic:
        return AmountBasis.MIXED
    if cumulative:
        return AmountBasis.YTD_CUMULATIVE
    return AmountBasis.PERIODIC if periodic else AmountBasis.UNKNOWN


def _read_measure(normal: str) -> _Reading | None:
    """A column that holds amounts. Budget, YTD and similar words qualify it."""
    for phrase, word in _BASIS_PHRASES:
        normal = normal.replace(phrase, word)
    words = normal.split()
    modifiers = _PLAN_WORDS | _ACTUAL_WORDS | _CUMULATIVE_WORDS | _PERIODIC_WORDS
    core = " ".join(word for word in words if word not in modifiers)
    present = set(words) & modifiers

    role: ColumnRole | None
    basis = _basis_from_words(present)
    tier = _SPECIFIC
    if core == "":
        role = ColumnRole.AMOUNT
    elif _is_month_column(core):
        role = ColumnRole.PERIOD_AMOUNT
    elif core in _MEASURE_NAMES:
        role, tier = _MEASURE_NAMES[core]
    elif core.startswith("period ") and core.removeprefix("period ") in _MEASURE_NAMES:
        role, tier = _MEASURE_NAMES[core.removeprefix("period ")]
        basis = AmountBasis.PERIODIC
    else:
        return None
    return _Reading(
        role=role,
        tier=tier,
        # A word in the name outranks what the role usually means: "YTD Movement" is cumulative.
        basis=basis if basis is not AmountBasis.UNKNOWN else _BASIS_OF_ROLE.get(role, basis),
        plan=bool(present & _PLAN_WORDS),
        actual=bool(present & _ACTUAL_WORDS),
    )


def _read_normal_name(normal: str) -> _Reading:
    if normal in _EITHER_ACCOUNT_NAMES:
        return _Reading(ColumnRole.ACCOUNT_CODE, _WEAK, either_account=True)
    if normal in _IDENTITY_NAMES:
        role, tier = _IDENTITY_NAMES[normal]
        return _Reading(role, tier, row_date=normal == "date")
    measure = _read_measure(normal)
    if measure is not None:
        return measure
    return _Reading(unnamed=bool(_UNNAMED_COLUMN.match(normal)))


def _read_name(name: str) -> _Reading:
    normal = " ".join(word for word in _normalise(name).split() if word not in _UNITS)
    if not normal:
        return _Reading()
    variance = bool(set(normal.split()) & _VARIANCE_WORDS)
    return replace(_read_normal_name(normal), variance=variance)


# --- Columns in the context of each other ------------------------------------------------------


def _resolve_either_account(readings: Sequence[_Reading]) -> list[_Reading]:
    named_roles = {reading.role for reading in readings if not reading.either_account}
    has_code = ColumnRole.ACCOUNT_CODE in named_roles
    has_name = ColumnRole.ACCOUNT_NAME in named_roles
    if not has_code and not has_name:
        return list(readings)  # Nothing to tell them apart, so it stays a weak suggestion.
    if has_code and has_name:
        # Both are taken, so it must not compete with the clear code column.
        role, tier = ColumnRole.UNASSIGNED, _NONE
    else:
        role = ColumnRole.ACCOUNT_NAME if has_code else ColumnRole.ACCOUNT_CODE
        tier = _GENERIC
    return [
        replace(reading, role=role, tier=tier) if reading.either_account else reading
        for reading in readings
    ]


def _resolve_unnamed_first_column(readings: Sequence[_Reading]) -> list[_Reading]:
    """Some exports leave the account column's header blank."""
    roles = {reading.role for reading in readings}
    has_account = bool(roles & {ColumnRole.ACCOUNT_CODE, ColumnRole.ACCOUNT_NAME})
    if not readings or not readings[0].unnamed or has_account or not roles & _AMOUNT_ROLES:
        return list(readings)
    return [replace(readings[0], role=ColumnRole.ACCOUNT_NAME, tier=_WEAK), *readings[1:]]


def _resolve_lone_total(readings: Sequence[_Reading]) -> list[_Reading]:
    """With nothing to be the total of, a "Total" or "Annual" column is the amount itself."""
    if any(reading.role in _AMOUNT_ROLES for reading in readings):
        return list(readings)
    return [
        replace(reading, role=ColumnRole.AMOUNT, tier=_WEAK)
        if reading.role is ColumnRole.TOTAL
        else reading
        for reading in readings
    ]


def _reason_for(reading: _Reading, fits: bool, conflict: bool) -> str:
    if reading.role is ColumnRole.UNASSIGNED:
        return "The column name does not match any known role."
    label = reading.role.value.replace("_", " ")
    if conflict:
        return f"More than one column reads as {label}. Please choose one."
    if not fits:
        return f"The column name reads as {label}, but its values do not look like that."
    if reading.tier < _GENERIC:
        return f"The column might be {label}, but nothing confirms it. Please check."
    return f"The column name reads as {label} and its values fit."


def _suggest_column(column: ColumnProfile, reading: _Reading, conflict: bool) -> RoleSuggestion:
    if reading.role is ColumnRole.UNASSIGNED:
        return RoleSuggestion(
            column.position, reading.role, _NONE, _reason_for(reading, True, False)
        )
    fits = column.inferred_type in _FITTING_TYPES[reading.role]
    confidence = reading.tier if fits and not conflict else min(reading.tier, _WEAK)
    return RoleSuggestion(
        column.position,
        reading.role,
        confidence,
        _reason_for(reading, fits, conflict),
        reading.basis,
    )


def _conflict_key(reading: _Reading) -> tuple[ColumnRole, AmountBasis]:
    # "Debit" and "YTD Debit" are different figures, not two candidates for one.
    return (reading.role, reading.basis)


def _conflicting_keys(readings: Iterable[_Reading]) -> frozenset[tuple[ColumnRole, AmountBasis]]:
    counts = Counter(
        _conflict_key(reading) for reading in readings if reading.role not in _ROLES_THAT_REPEAT
    )
    return frozenset(key for key, count in counts.items() if count > 1)


# --- The dataset as a whole --------------------------------------------------------------------


@dataclass(frozen=True)
class _NameWords:
    plan: bool = False
    actual: bool = False
    trial_balance: bool = False
    variance: bool = False

    @property
    def any(self) -> bool:
        return self.plan or self.actual or self.trial_balance


def _words_in(text: str | None) -> _NameWords:
    if not text:
        return _NameWords()
    normal = _normalise(text)
    words = set(normal.split())
    return _NameWords(
        plan=bool(words & _PLAN_WORDS),
        actual=bool(words & _ACTUAL_WORDS),
        trial_balance="tb" in words or "trial balance" in normal,
        variance=bool(words & _VARIANCE_WORDS),
    )


@dataclass(frozen=True)
class _KindCall:
    kind: DatasetKind
    confidence: float
    reason: str


def _unknown(reason: str) -> _KindCall:
    return _KindCall(DatasetKind.UNKNOWN, _NONE, reason)


def _decide_from_weak_evidence(
    has_months: bool, local: _NameWords, file_words: _NameWords
) -> _KindCall:
    """Nothing in the table settles it. Nothing returned from here is pre-selected."""
    # A file name covers every sheet in a workbook, so it is a hint and never proof.
    hint = _NameWords() if local.any else file_words
    if hint.plan and (hint.actual or hint.trial_balance):
        return _unknown("The file name points to both a budget and actuals. Please choose.")
    if hint.plan:
        return _KindCall(DatasetKind.BUDGET, _WEAK, "Only the file name says budget or plan.")
    if has_months and not (local.actual or hint.actual or hint.trial_balance):
        return _unknown("Months across could be a budget or monthly actuals. Please choose.")
    return _KindCall(
        DatasetKind.TRIAL_BALANCE, _WEAK, "It has accounts and amounts, which proves little."
    )


def _decide_kind(
    readings: Sequence[_Reading], sheet: _NameWords, file_words: _NameWords
) -> _KindCall:
    roles = {reading.role for reading in readings}
    has_pair = {ColumnRole.DEBIT, ColumnRole.CREDIT} <= roles
    has_transactions = ColumnRole.TRANSACTION_DETAIL in roles

    if not roles & _ACCOUNT_ROLES:
        return _unknown("No column reads as an account, so this is not a recognised dataset.")
    if not roles & _AMOUNT_ROLES:
        return _unknown("No column reads as an amount, so this is not a recognised dataset.")
    if sheet.variance or any(reading.variance for reading in readings):
        return _unknown("It compares figures, so it is a report and not source data.")

    local = _NameWords(
        plan=sheet.plan or any(reading.plan for reading in readings),
        actual=sheet.actual or any(reading.actual for reading in readings),
        trial_balance=sheet.trial_balance,
    )
    if local.plan and (local.actual or local.trial_balance or has_pair):
        return _unknown("The evidence points to both a budget and actuals. Please choose.")
    if local.plan:
        return _KindCall(DatasetKind.BUDGET, 0.90, "A name says budget or plan, with amounts.")
    if local.trial_balance and has_transactions:
        return _unknown("A name says trial balance, but it has transaction columns. Please choose.")
    if local.trial_balance:
        tier = 0.95 if has_pair else 0.85
        return _KindCall(DatasetKind.TRIAL_BALANCE, tier, "A name says trial balance.")
    if has_transactions:
        return _KindCall(DatasetKind.GENERAL_LEDGER, 0.85, "It has transaction columns.")
    if has_pair and any(reading.row_date for reading in readings):
        return _KindCall(
            DatasetKind.GENERAL_LEDGER, _WEAK, "Debits and credits with a date look like entries."
        )
    if has_pair:
        return _KindCall(DatasetKind.TRIAL_BALANCE, 0.90, "It has debit and credit columns.")
    if ColumnRole.OPENING_BALANCE in roles and roles & _BALANCE_CHANGE_ROLES:
        return _KindCall(DatasetKind.TRIAL_BALANCE, 0.85, "It has opening and later balances.")
    return _decide_from_weak_evidence(ColumnRole.PERIOD_AMOUNT in roles, local, file_words)


def _limited_by_columns(call: _KindCall, columns: Iterable[RoleSuggestion]) -> _KindCall:
    """A kind is never surer than the columns it rests on.

    A description is not an account: a bank statement has one too. So a kind also needs an account
    code or a column that clearly names the account.
    """
    if call.kind is DatasetKind.UNKNOWN or call.confidence <= _WEAK:
        return call
    resting = [c for c in columns if c.role in _AMOUNT_ROLES or c.role in _ACCOUNT_ROLES]
    clear_account = any(
        c.role is ColumnRole.ACCOUNT_CODE
        or (c.role is ColumnRole.ACCOUNT_NAME and c.confidence >= _SPECIFIC)
        for c in resting
    )
    if clear_account and all(c.confidence >= _GENERIC for c in resting):
        return call
    return replace(
        call,
        confidence=_WEAK,
        reason=f"{call.reason} Some of the columns it rests on are uncertain.",
    )


def _dataset_basis(columns: Iterable[RoleSuggestion]) -> AmountBasis:
    bases = {column.amount_basis for column in columns if column.role in _AMOUNT_ROLES}
    if bases <= {AmountBasis.UNKNOWN}:
        return AmountBasis.UNKNOWN
    return next(iter(bases)) if len(bases) == 1 else AmountBasis.MIXED


def _missing_role_issues(kind: DatasetKind, roles: set[ColumnRole]) -> list[FileIssue]:
    issues = []
    if kind is DatasetKind.UNKNOWN:
        return []
    if (ColumnRole.DEBIT in roles) != (ColumnRole.CREDIT in roles):
        issues.append(
            FileIssue(
                Severity.WARN,
                "role_missing",
                "It has only one of the debit and credit columns. Please identify the other.",
            )
        )
    if kind is DatasetKind.BUDGET and not roles & {ColumnRole.PERIOD, ColumnRole.PERIOD_AMOUNT}:
        issues.append(
            FileIssue(
                Severity.WARN,
                "role_missing",
                "This budget has no monthly columns or period column, so it needs phasing.",
            )
        )
    return issues


def suggest_structure(
    dataset: DatasetProfile, source_name: str | None = None
) -> StructureSuggestion:
    """Suggest the dataset's kind and each column's role, for a person to confirm.

    ``source_name`` is the uploaded file's name. It is a hint only, and a CSV has no sheet name.
    """
    columns = dataset.columns
    readings = _resolve_either_account([_read_name(column.name) for column in columns])
    readings = _resolve_unnamed_first_column(readings)
    readings = _resolve_lone_total(readings)
    conflicts = _conflicting_keys(readings)
    in_conflict = [
        reading.role not in _ROLES_THAT_REPEAT and _conflict_key(reading) in conflicts
        for reading in readings
    ]
    suggestions = tuple(
        _suggest_column(column, reading, conflict)
        for column, reading, conflict in zip(columns, readings, in_conflict, strict=True)
    )

    call = _limited_by_columns(
        _decide_kind(readings, _words_in(dataset.name), _words_in(source_name)), suggestions
    )
    issues = [
        FileIssue(
            Severity.WARN,
            "role_conflict",
            "More than one column could fill this column's role. Please choose one.",
            f"column {column.position + 1}",
        )
        for column, conflict in zip(columns, in_conflict, strict=True)
        if conflict
    ]
    issues += _missing_role_issues(call.kind, {reading.role for reading in readings})
    if call.kind is DatasetKind.UNKNOWN:
        issues.append(FileIssue(Severity.WARN, "dataset_kind_unknown", call.reason))

    has_months = any(reading.role is ColumnRole.PERIOD_AMOUNT for reading in readings)
    return StructureSuggestion(
        kind=call.kind,
        confidence=call.confidence,
        reason=call.reason,
        layout=TableLayout.MONTHS_ACROSS if has_months else TableLayout.LONG,
        amount_basis=_dataset_basis(suggestions),
        columns=suggestions,
        issues=tuple(issues),
    )
