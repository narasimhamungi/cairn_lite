"""The run file, ``run.toml``, that describes one dataset folder.

Every key is checked, unknown keys are refused, and amounts are written as text so that no
figure passes through a float. File paths are relative to the folder and may not leave it.
A run covers one to twelve months of one financial year.

A run done under a waiver of separation of duties lists the waived rules in
``[review] self_reviewed`` and describes each waiver in a ``[[waiver]]`` table. Every output
then carries the label, and the pack's appendix lists the waivers.

A pack prepared again after review gives its ``[review] version``, and each sentence
a reviewer reworded in a ``[[narrative]]`` table, which replaces the template's sentence about
that line. ``[review] approval = "mapping"`` says that ``approved_by`` approved only the
mapping decisions, because the pack itself is approved afterwards, in the web app.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Final

from cairn_calc.budget import Materiality
from cairn_core.analysis.amounts import parse_month
from cairn_core.authz.sod import waiver_problem

RUN_FILE: Final = "run.toml"
OPENING: Final = "OPENING"
# The ledger name management adjustments are posted under.
ADJUSTMENT_LEDGER: Final = "adjustments"
MAX_MONTHS: Final = 12
# Months between periods: 1 for monthly figures, 3 for quarterly ones dated at quarter end.
PERIOD_STEPS: Final = (1, 3, 12)
# How amounts in the files are written, and the suffix the commentary shows for each.
AMOUNT_SCALES: Final = MappingProxyType({"units": "", "thousands": "k", "millions": "m"})
COLUMN_ROLES: Final = frozenset(
    {
        "account_code",
        "account_name",
        "account_type",
        "account_group",
        "debit",
        "credit",
        "amount",
        "period",
    }
)
_SECTIONS: Final = {"company", "periods", "materiality", "review", "actuals", "budget"}
_KEYS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "company": frozenset({"name", "currency", "amounts_in"}),
        "periods": frozenset({"first", "reporting", "every"}),
        "materiality": frozenset(
            {"variance_amount", "variance_percent", "mapping_amount", "management_tolerance"}
        ),
        "review": frozenset(
            {
                "decisions",
                "prepared_by",
                "approved_by",
                "prior",
                "rules",
                "closing",
                "adjustments",
                "management",
                "previous",
                "self_reviewed",
                "version",
                "approval",
            }
        ),
        "file": frozenset(
            {"file", "ledger", "entity", "sheet", "columns", "control_rows", "control_debits"}
        ),
        "waiver": frozenset({"rule", "reason", "recorded_by", "recorded_on", "acknowledged_by"}),
        "narrative": frozenset({"section", "line", "text", "edited_by"}),
    }
)
# Sections a run file may leave out.
_OPTIONAL_SECTIONS: Final = frozenset({"waiver", "narrative"})
# What ``approved_by`` approved: the whole run, or only its mapping decisions.
APPROVALS: Final = ("run", "mapping")
# The two parts of the commentary, as results.json names them.
NARRATIVE_SECTIONS: Final = ("year_to_date", "reporting_month")
MAX_SENTENCE: Final = 500
# A budget may also carry the SHA-256 of the file as approved, which locks it.
_BUDGET_KEYS: Final = _KEYS["file"] | {"locked_sha256"}
_ACTUALS_KEYS: Final = _KEYS["file"] | {"movements"}
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
# A sentence's key: the profit and loss line it is about, or "none" (see commentary.py).
_SENTENCE_KEY: Final = re.compile(r"PL\.[A-Z_]+|none")


class ConfigError(ValueError):
    """The run file is missing, malformed, or describes something Cairn cannot run."""


@dataclass(frozen=True, slots=True)
class FileSpec:
    file: Path
    ledger: str
    entity: str
    sheet: str | None = None
    columns: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    control_rows: int | None = None
    control_debits: Decimal | None = None
    locked_sha256: str | None = None
    # The user states that these rows are monthly movements, which skips the cumulative check.
    movements: bool = False


@dataclass(frozen=True, slots=True)
class WaiverNote:
    """A waiver of separation of duties that a run was done under, as its pack lists it."""

    rule: str
    reason: str
    recorded_by: str
    recorded_on: str  # YYYY-MM-DD
    acknowledged_by: str | None = None


@dataclass(frozen=True, slots=True)
class NarrativeEdit:
    """A reviewer's wording for the sentence about ``line`` in one part of the commentary."""

    section: str  # one of NARRATIVE_SECTIONS
    line: str  # a sentence key: a Standard Chart line, or "none"
    text: str
    edited_by: str


@dataclass(frozen=True, slots=True)
class RunConfig:
    folder: Path
    company: str
    currency: str
    months: tuple[str, ...]
    reporting: str
    variance: Materiality
    mapping_material: Decimal
    actuals: tuple[FileSpec, ...]
    budgets: tuple[FileSpec, ...]
    decisions: Path
    prepared_by: str
    approved_by: str
    prior: Path | None = None
    rules: Path | None = None
    step: int = 1
    amounts_in: str = "units"
    closing: Path | None = None
    adjustments: Path | None = None
    management: Path | None = None
    previous: Path | None = None
    management_tolerance: Decimal = Decimal(0)
    self_reviewed: tuple[str, ...] = ()  # the waived rules, such as ("SOD-02", "SOD-03")
    waivers: tuple[WaiverNote, ...] = ()
    version: int = 1
    approval: str = "run"  # one of APPROVALS
    narrative: tuple[NarrativeEdit, ...] = ()

    def relative(self, path: Path) -> str:
        """A path inside the folder, written the same way on every machine."""
        return path.relative_to(self.folder).as_posix()


def _table(data: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ConfigError(f"{key}: missing section")
    return value


def _check_keys(data: Mapping[str, object], allowed: frozenset[str], where: str) -> None:
    for key in data:
        if key not in allowed:
            raise ConfigError(f"{where}.{key}: unknown key")


def _text(data: Mapping[str, object], key: str, where: str, *, required: bool = True) -> str:
    value = data.get(key)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}.{key}: must be non-empty text")
    return value.strip()


def _amount(data: Mapping[str, object], key: str, where: str) -> Decimal:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ConfigError(f'{where}.{key}: write amounts as text, for example "2500"')
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise ConfigError(f"{where}.{key}: not an amount") from None
    if not amount.is_finite() or amount < 0:
        raise ConfigError(f"{where}.{key}: must be zero or more")
    return amount


def _path(folder: Path, value: object, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key}: must be a file name")
    for flavour in (PurePosixPath(value), PureWindowsPath(value)):
        if flavour.is_absolute() or flavour.drive or ".." in flavour.parts:
            raise ConfigError(f"{key}: must be a file inside the dataset folder")
    path = (folder / value).resolve()
    if not path.is_relative_to(folder) or not path.is_file():
        raise ConfigError(f"{key}: file not found in the dataset folder")
    return path


def _optional_path(folder: Path, data: Mapping[str, object], key: str, where: str) -> Path | None:
    return None if key not in data else _path(folder, data[key], f"{where}.{key}")


def _months(periods: Mapping[str, object]) -> tuple[tuple[str, ...], str, int]:
    labels: list[str] = []
    for key in ("first", "reporting"):
        label = parse_month(_text(periods, key, "periods"))
        if label is None or label != _text(periods, key, "periods"):
            raise ConfigError(f"periods.{key}: write the month as YYYY-MM")
        labels.append(label)
    first, reporting = labels
    step = periods.get("every", 1)
    if type(step) is not int or step not in PERIOD_STEPS:
        raise ConfigError("periods.every: must be 1 (monthly), 3 (quarterly) or 12 (annual)")
    year, month = int(first[:4]), int(first[5:])
    months: list[str] = []
    for offset in range(MAX_MONTHS):
        if offset % step == 0:
            months.append(f"{year:04d}-{month:02d}")
            if months[-1] == reporting:
                return tuple(months), reporting, step
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    raise ConfigError(
        f"periods: reporting must be a period end within {MAX_MONTHS} months on or after first"
    )


def _scale(company: Mapping[str, object]) -> str:
    scale = company.get("amounts_in", "units")
    if not isinstance(scale, str) or scale not in AMOUNT_SCALES:
        raise ConfigError("company.amounts_in: must be units, thousands or millions")
    return scale


def _columns(data: Mapping[str, object], where: str) -> Mapping[str, str]:
    raw = data.get("columns", {})
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}.columns: must be a table of role = column name")
    columns = {}
    for role, name in raw.items():
        if role not in COLUMN_ROLES:
            raise ConfigError(f"{where}.columns.{role}: unknown column role")
        if not isinstance(name, str) or not name.strip():
            raise ConfigError(f"{where}.columns.{role}: must be a column name")
        columns[role] = name
    return MappingProxyType(columns)


def _lock(data: Mapping[str, object], where: str) -> str | None:
    value = data.get("locked_sha256")
    if value is None:
        return None
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ConfigError(f"{where}.locked_sha256: must be the file's SHA-256 in lower-case hex")
    return value


def _file_spec(folder: Path, data: object, where: str) -> FileSpec:
    if not isinstance(data, dict):
        raise ConfigError(f"{where}: must be a table")
    _check_keys(data, _BUDGET_KEYS if where == "budget" else _ACTUALS_KEYS, where)
    movements = data.get("movements", False)
    if not isinstance(movements, bool):
        raise ConfigError(f"{where}.movements: must be true or false")
    rows = data.get("control_rows")
    if rows is not None and (isinstance(rows, bool) or not isinstance(rows, int) or rows < 0):
        raise ConfigError(f"{where}.control_rows: must be a whole number of rows")
    sheet = _text(data, "sheet", where, required=False) or None
    return FileSpec(
        file=_path(folder, data.get("file"), f"{where}.file"),
        ledger=_text(data, "ledger", where),
        entity=_text(data, "entity", where),
        sheet=sheet,
        columns=_columns(data, where),
        control_rows=rows,
        control_debits=(
            _amount(data, "control_debits", where) if "control_debits" in data else None
        ),
        locked_sha256=_lock(data, where),
        movements=movements,
    )


def _budgets(folder: Path, data: object) -> tuple[FileSpec, ...]:
    """One ``[budget]`` table, or a ``[[budget]]`` list with one file per ledger."""
    items = data if isinstance(data, list) else [data]
    budgets = tuple(_file_spec(folder, item, "budget") for item in items)
    ledgers = [spec.ledger for spec in budgets]
    if not budgets or len(set(ledgers)) != len(ledgers):
        raise ConfigError("budget: list one budget file for each ledger")
    return budgets


def _self_reviewed(review: Mapping[str, object]) -> tuple[str, ...]:
    rules = review.get("self_reviewed", [])
    if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
        raise ConfigError('review.self_reviewed: write a list of rules, such as ["SOD-03"]')
    for rule in rules:
        problem = waiver_problem(rule)
        if problem is not None:
            raise ConfigError(f"review.self_reviewed: {problem}")
    if len(set(rules)) != len(rules):
        raise ConfigError("review.self_reviewed: list each rule once")
    return tuple(sorted(rules))


def _waiver(data: object) -> WaiverNote:
    if not isinstance(data, dict):
        raise ConfigError("waiver: must be a table")
    _check_keys(data, _KEYS["waiver"], "waiver")
    rule = _text(data, "rule", "waiver")
    problem = waiver_problem(rule)
    if problem is not None:
        raise ConfigError(f"waiver.rule: {problem}")
    recorded_on = _text(data, "recorded_on", "waiver")
    try:
        if not _DATE.fullmatch(recorded_on):
            raise ValueError(recorded_on)
        date.fromisoformat(recorded_on)
    except ValueError:
        raise ConfigError("waiver.recorded_on: write the date as YYYY-MM-DD") from None
    return WaiverNote(
        rule=rule,
        reason=_text(data, "reason", "waiver"),
        recorded_by=_text(data, "recorded_by", "waiver"),
        recorded_on=recorded_on,
        acknowledged_by=_text(data, "acknowledged_by", "waiver", required=False) or None,
    )


def _waivers(data: Mapping[str, object], self_reviewed: tuple[str, ...]) -> tuple[WaiverNote, ...]:
    """One ``[[waiver]]`` for each self-reviewed rule, and none for any other."""
    raw = data.get("waiver", [])
    if not isinstance(raw, list):
        raise ConfigError("waiver: list each waiver as a [[waiver]] table")
    notes = tuple(sorted((_waiver(item) for item in raw), key=lambda note: note.rule))
    rules = [note.rule for note in notes]
    if len(set(rules)) != len(rules) or tuple(rules) != self_reviewed:
        raise ConfigError("waiver: describe one waiver for each rule in review.self_reviewed")
    return notes


def _version(review: Mapping[str, object]) -> int:
    version = review.get("version", 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ConfigError("review.version: write a whole number, 1 or more")
    return version


def _approval(review: Mapping[str, object]) -> str:
    approval = review.get("approval", APPROVALS[0])
    if approval not in APPROVALS:
        raise ConfigError(f"review.approval: write {' or '.join(map(repr, APPROVALS))}")
    return str(approval)


def _sentence(data: Mapping[str, object]) -> str:
    """A reviewer's sentence: one line of printable text, as the web app keeps it."""
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ConfigError("narrative.text: must be non-empty text")
    if not text.isprintable() or len(text) > MAX_SENTENCE:
        raise ConfigError(
            f"narrative.text: write one line of at most {MAX_SENTENCE} printable characters"
        )
    return text.strip()


def _edit(data: object) -> NarrativeEdit:
    if not isinstance(data, dict):
        raise ConfigError("narrative: must be a table")
    _check_keys(data, _KEYS["narrative"], "narrative")
    section = _text(data, "section", "narrative")
    if section not in NARRATIVE_SECTIONS:
        raise ConfigError(f"narrative.section: write {' or '.join(map(repr, NARRATIVE_SECTIONS))}")
    line = _text(data, "line", "narrative")
    if not _SENTENCE_KEY.fullmatch(line):
        raise ConfigError('narrative.line: write a Standard Chart line, such as "PL.REV"')
    return NarrativeEdit(section, line, _sentence(data), _text(data, "edited_by", "narrative"))


def _narrative(data: Mapping[str, object]) -> tuple[NarrativeEdit, ...]:
    """The reviewers' sentences, at most one for each line in each part of the commentary."""
    raw = data.get("narrative", [])
    if not isinstance(raw, list):
        raise ConfigError("narrative: list each sentence as a [[narrative]] table")
    edits = tuple(sorted((_edit(item) for item in raw), key=lambda e: (e.section, e.line)))
    if len({(edit.section, edit.line) for edit in edits}) != len(edits):
        raise ConfigError("narrative: give at most one sentence for each line in each section")
    return edits


def _read(folder: Path) -> Mapping[str, object]:
    path = folder / RUN_FILE
    if not path.is_file():
        raise ConfigError(f"{RUN_FILE}: not found in the dataset folder")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{RUN_FILE}: not valid TOML ({error})") from None


def load_config(folder: Path) -> RunConfig:
    """Read and check a dataset folder's run file."""
    folder = folder.resolve()
    data = _read(folder)
    sections = {name: _table(data, name) for name in _SECTIONS - {"actuals", "budget"}}
    if "budget" not in data:
        raise ConfigError("budget: missing section")
    _check_keys(data, frozenset(_SECTIONS | _OPTIONAL_SECTIONS), "run")
    for name in ("company", "periods", "materiality", "review"):
        _check_keys(sections[name], _KEYS[name], name)
    actuals = data.get("actuals")
    if not isinstance(actuals, list) or not actuals:
        raise ConfigError("actuals: list at least one [[actuals]] file")
    months, reporting, step = _months(sections["periods"])
    materiality, review = sections["materiality"], sections["review"]
    self_reviewed = _self_reviewed(review)
    return RunConfig(
        folder=folder,
        company=_text(sections["company"], "name", "company"),
        currency=_text(sections["company"], "currency", "company", required=False) or "GBP",
        months=months,
        reporting=reporting,
        variance=Materiality(
            amount=_amount(materiality, "variance_amount", "materiality"),
            percent=_amount(materiality, "variance_percent", "materiality"),
        ),
        mapping_material=_amount(materiality, "mapping_amount", "materiality"),
        actuals=tuple(_file_spec(folder, item, "actuals") for item in actuals),
        budgets=_budgets(folder, data["budget"]),
        decisions=_path(folder, review.get("decisions"), "review.decisions"),
        prepared_by=_text(review, "prepared_by", "review"),
        approved_by=_text(review, "approved_by", "review"),
        prior=_optional_path(folder, review, "prior", "review"),
        rules=_optional_path(folder, review, "rules", "review"),
        step=step,
        amounts_in=_scale(sections["company"]),
        closing=_optional_path(folder, review, "closing", "review"),
        adjustments=_optional_path(folder, review, "adjustments", "review"),
        management=_optional_path(folder, review, "management", "review"),
        previous=_optional_path(folder, review, "previous", "review"),
        management_tolerance=(
            _amount(materiality, "management_tolerance", "materiality")
            if "management_tolerance" in materiality
            else Decimal(0)
        ),
        self_reviewed=self_reviewed,
        waivers=_waivers(data, self_reviewed),
        version=_version(review),
        approval=_approval(review),
        narrative=_narrative(data),
    )
