"""The next period: comparing a run with the run before it.

``review.previous`` names the previous run's ``results.json``, copied into the dataset folder.
Every difference found is a warning, never a block: it tells the reviewer what changed since
the last pack, and the pack itself can still be right.

- **Layout.** A file whose amounts, codes or periods are now read from differently named
  columns, or whose kind or layout changed (``layout_changed``).
- **Accounts.** Accounts that are new, accounts that have gone, and accounts now mapped to a
  different line. The previous run's ``mapping.csv`` is the file to use as ``review.prior``,
  so last period's decisions are reused and only these accounts need a fresh look.
- **Restatements.** Within the same year, a month's P&L figure or the balance sheet at the
  previous reporting period that differs from what the previous run reported: something was
  posted into a period that was already reported.
- **Year end.** When the previous run reported the period just before this run's first one,
  this run's opening balances must equal its closing balance sheet, with last year's profit
  and dividends closed into retained earnings.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

from cairn_core.analysis.config import OPENING, PERIOD_STEPS, RunConfig
from cairn_core.analysis.inputs import LoadedFile, SourceRow
from cairn_core.analysis.packs import PackCheck, PackFinding, finding
from cairn_core.analysis.statements import Figures, Statements, balance_totals
from cairn_core.analysis.tables import ReviewError
from cairn_core.mapping.chart import StandardChart, exact_arithmetic
from cairn_core.mapping.validate import MappingLine

PROFIT: Final = "PL.PROFIT"
RETAINED: Final = "BS.EQUITY.RETAINED"
DIVIDENDS: Final = "BS.EQUITY.DIVIDENDS"
MONTH: Final = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
MONTHS_IN_YEAR: Final = 12


@dataclass(frozen=True, slots=True)
class PreviousRun:
    company: str
    reporting: str
    months: tuple[str, ...]
    step: int
    layouts: Mapping[tuple[str, str], str]
    accounts: Mapping[tuple[str, str], str | None]
    actual_by_month: Mapping[str, Figures]
    balance_sheet: Figures | None
    profit: Decimal | None


def _figures(data: object) -> Figures:
    if not isinstance(data, dict):
        raise ValueError("figures")
    return {str(code): Decimal(str(amount)) for code, amount in data.items()}


def _parse(document: dict[str, object]) -> PreviousRun:
    files = document["files"]
    mapping = document["mapping"]
    if not isinstance(files, list) or not isinstance(mapping, dict):
        raise ValueError("files or mapping")
    layouts = {
        (str(item["ledger"]), str(item["kind"])): str(item.get("layout_fingerprint", ""))
        for item in files
    }
    accounts = {
        (str(item["ledger"]), str(item["account_code"])): item["final_line"]
        for item in mapping["accounts"]
    }
    statements = document.get("statements")
    by_month: dict[str, Figures] = {}
    balance_sheet = profit = None
    if isinstance(statements, dict):
        by_month = {m: _figures(f) for m, f in statements["actual_by_month"].items()}
        balance_sheet = _figures(statements["balance_sheet"])
        profit = Decimal(str(statements["year_to_date"][PROFIT]["actual"]))
    months = document["months"]
    reporting = document["reporting"]
    step = document.get("every", 1)
    if not isinstance(months, list) or not months:
        raise ValueError("months")
    if not all(isinstance(label, str) and MONTH.fullmatch(label) for label in (*months, reporting)):
        raise ValueError("month label")
    if type(step) is not int or step not in PERIOD_STEPS:
        raise ValueError("every")
    return PreviousRun(
        str(document["company"]),
        str(reporting),
        tuple(str(month) for month in months),
        int(step),
        layouts,
        accounts,
        by_month,
        balance_sheet,
        profit,
    )


def load_previous(path: Path) -> PreviousRun:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError("not an object")
        return _parse(document)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, InvalidOperation):
        raise ReviewError(f"{path.name}: is not the results.json of a Cairn run") from None


def _later(label: str, months: int) -> str:
    """The month ``months`` after ``label``."""
    index = int(label[:4]) * 12 + int(label[5:]) - 1 + months
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def _layout_findings(previous: PreviousRun, files: Sequence[LoadedFile]) -> list[PackFinding]:
    return [
        finding(
            PackCheck.PREVIOUS_RUN,
            "layout_changed",
            blocks=False,
            ledger=loaded.spec.ledger,
            entity=loaded.spec.entity,
        )
        for loaded in files
        if previous.layouts.get((loaded.spec.ledger, loaded.kind.value), loaded.layout_fingerprint)
        not in ("", loaded.layout_fingerprint)
    ]


def _account_findings(
    previous: PreviousRun, current: Mapping[tuple[str, str], str | None]
) -> list[PackFinding]:
    found = []
    for key in sorted(current.keys() | previous.accounts.keys()):
        ledger, code = key
        if key not in previous.accounts:
            code_name = "new_account"
        elif key not in current:
            code_name = "account_gone"
        elif None not in (current[key], previous.accounts[key]) and (
            current[key] != previous.accounts[key]
        ):
            code_name = "mapping_changed"
        else:
            continue
        found.append(
            finding(
                PackCheck.PREVIOUS_RUN,
                code_name,
                blocks=False,
                ledger=ledger,
                account_code=code,
                line_code=current.get(key),
            )
        )
    return found


def _differences(
    kind: str, period: str, before: Figures, after: Figures, chart: StandardChart
) -> list[PackFinding]:
    """Every postable line whose figure moved from ``before`` to ``after``."""
    found = []
    for line in chart.lines:
        if not line.is_postable or line.code not in after:
            continue
        with exact_arithmetic():
            difference = after[line.code] - before.get(line.code, Decimal(0))
        if difference != 0:
            found.append(
                finding(
                    PackCheck.PREVIOUS_RUN,
                    kind,
                    blocks=False,
                    line_code=line.code,
                    period=period,
                    amount=difference,
                )
            )
    return found


def _restated(
    previous: PreviousRun,
    statements: Statements,
    rows: Sequence[SourceRow],
    lines: Sequence[MappingLine],
    chart: StandardChart,
) -> list[PackFinding]:
    found = []
    for month in statements.months:
        if month in previous.actual_by_month and month <= previous.reporting:
            before, after = previous.actual_by_month[month], statements.actual_pl[month]
            found += _differences("restated_month", month, before, after, chart)
    if previous.balance_sheet is not None and previous.reporting in statements.months:
        held = [row for row in rows if row.period == OPENING or row.period <= previous.reporting]
        then = balance_totals(held, lines, chart)
        found += _differences(
            "restated_balance", previous.reporting, previous.balance_sheet, then, chart
        )
    return found


def _year_end(
    previous: PreviousRun,
    config: RunConfig,
    rows: Sequence[SourceRow],
    lines: Sequence[MappingLine],
    chart: StandardChart,
) -> list[PackFinding]:
    if previous.balance_sheet is None or previous.profit is None:
        return []
    ends_year = _later(previous.months[0], MONTHS_IN_YEAR - previous.step) == previous.reporting
    if not ends_year or _later(previous.reporting, config.step) != config.months[0]:
        return []
    closing = dict(previous.balance_sheet)
    with exact_arithmetic():
        closing[RETAINED] = (
            closing.get(RETAINED, Decimal(0)) + previous.profit + closing.get(DIVIDENDS, Decimal(0))
        )
    closing[DIVIDENDS] = Decimal(0)
    opening = balance_totals([row for row in rows if row.period == OPENING], lines, chart)
    return _differences("opening_mismatch", OPENING, closing, opening, chart)


def previous_findings(
    config: RunConfig,
    files: Sequence[LoadedFile],
    current: Mapping[tuple[str, str], str | None],
    statements: Statements | None,
    rows: Sequence[SourceRow],
    lines: Sequence[MappingLine],
    chart: StandardChart,
) -> list[PackFinding]:
    """Everything that changed since the run named in ``review.previous``."""
    if config.previous is None:
        return []
    previous = load_previous(config.previous)
    if previous.company != config.company:
        raise ReviewError(f"{config.previous.name}: is a run for another company")
    if previous.reporting > config.reporting:
        raise ReviewError(f"{config.previous.name}: reports a later period than this run")
    found = _layout_findings(previous, files) + _account_findings(previous, current)
    # Figures from a monthly run and a quarterly run cover different spans, so they are
    # not compared.
    if statements is not None and previous.step == config.step:
        found += _restated(previous, statements, rows, lines, chart)
        found += _year_end(previous, config, rows, lines, chart)
    return found
