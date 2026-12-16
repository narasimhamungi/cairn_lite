"""Rendering a run's management pack: ``pack.html`` and ``pack.xlsx``.

Every output is deterministic. The HTML is one self-contained file with inline CSS and SVG,
and every string from a source file passes through ``html.escape``. The workbook holds values
only: strings are stored as strings, so a name such as ``=1+1`` is never a formula, and its
properties carry a fixed date. Its hash covers cell values, because the zip container records
the time it was written.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from html import escape
from pathlib import Path
from typing import Final

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.worksheet.worksheet import Worksheet

from cairn_calc.budget import LineVariance
from cairn_core.analysis.adjustments import Reconciled, reconciliation
from cairn_core.analysis.commentary import COMMENTED_LINES, Sentence
from cairn_core.analysis.config import RunConfig
from cairn_core.analysis.packs import PackFinding
from cairn_core.analysis.pipeline import RunResult, shown_codes, standard_chart
from cairn_core.analysis.statements import Statements
from cairn_core.authz.sod import RULES, self_review_line
from cairn_core.mapping.chart import Statement

RESULTS: Final = "results.json"
PACK_HTML: Final = "pack.html"
PACK_XLSX: Final = "pack.xlsx"
FIXED_DATE: Final = datetime(2026, 1, 1)
PERIOD_WORDS: Final = {1: "Month", 3: "Quarter", 12: "Year"}
_MODIFIED: Final = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
_MONTH_NAMES: Final = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip
_CSS: Final = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6a64;--line:#dedbd2;--card:#ffffff;
--good:#2f7d5b;--bad:#b4442f;--warn:#9a6b10;--accent:#2d5c88}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecebe6;--muted:#a3a198;
--line:#3a3934;--card:#1f1f1c;--good:#6cc39b;--bad:#ec8a73;--warn:#e0b75a;--accent:#8fb8e0}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 8px}
.muted{color:var(--muted)}.badge{display:inline-block;padding:2px 10px;border-radius:999px;
font-weight:600;font-size:13px}.ok{background:var(--good);color:var(--bg)}
.blocked{background:var(--bad);color:var(--bg)}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 16px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{padding:4px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.total td{font-weight:600}.good{color:var(--good)}.bad{color:var(--bad)}
.warn{color:var(--warn)}svg text{fill:var(--fg);font-size:12px}
ul.comment li{margin-bottom:6px}
"""


def _number(amount: Decimal) -> str:
    whole = amount.quantize(Decimal(1))
    return f"{whole if whole else Decimal(0):,}"


def month_name(label: str) -> str:
    return f"{_MONTH_NAMES[int(label[5:]) - 1]} {label[:4]}"


def year_start(config: RunConfig) -> str:
    """The first month the year to date covers: the start of the first period."""
    first = config.months[0]
    index = int(first[:4]) * 12 + int(first[5:]) - config.step
    return month_name(f"{index // 12:04d}-{index % 12 + 1:02d}")


def period_name(config: RunConfig) -> str:
    """The reporting period: a month, or the quarter or year that ends in it."""
    month = month_name(config.reporting)
    return month if config.step == 1 else f"the {period_word(config).lower()} to {month}"


def period_word(config: RunConfig) -> str:
    return PERIOD_WORDS[config.step]


def amounts_note(config: RunConfig) -> str:
    scale = "" if config.amounts_in == "units" else f" {config.amounts_in}"
    return f"Amounts in {config.currency}{scale}."


def waiver_rows(config: RunConfig) -> list[tuple[str, ...]]:
    """The appendix's rows: one per waiver the run was done under."""
    return [
        (
            note.rule,
            RULES[note.rule],
            note.reason,
            note.recorded_by,
            note.recorded_on,
            note.acknowledged_by or "Nobody else held a role.",
        )
        for note in config.waivers
    ]


WAIVER_HEADER: Final = (
    "Rule", "What the rule asks", "Reason", "Recorded by", "Recorded on", "Acknowledged by",
)  # fmt: skip


def _cells(values: Iterable[str], tag: str = "td") -> str:
    return "".join(f"<{tag}>{value}</{tag}>" for value in values)


def _findings_table(findings: Sequence[PackFinding]) -> str:
    if not findings:
        return '<p class="muted">No findings.</p>'
    rows = []
    for item in findings:
        where = ", ".join(
            f"{label} {escape(str(value))}"
            for label, value in (
                ("ledger", item.ledger),
                ("account", item.account_code),
                ("line", item.line_code),
                ("entity", item.entity),
                ("period", item.period),
                ("row", item.row),
                ("column", item.column),
            )
            if value is not None
        )
        level = (
            '<span class="bad">blocks</span>'
            if item.blocks
            else '<span class="warn">warning</span>'
        )
        amount = "" if item.amount is None else _number(item.amount)
        rows.append(
            f"<tr><td>{level}</td><td>{escape(item.check.value)}</td>"
            f"<td>{escape(item.message)}</td><td>{where}</td><td class=n>{amount}</td></tr>"
        )
    head = _cells(("Level", "Check", "Finding", "Where", '<span class="n">Amount</span>'), "th")
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(rows)}</table></div>'


def _shown_variance(item: LineVariance) -> Decimal:
    """A variance a reader reads as better when positive, on every line."""
    return -item.variance


def _variance_cell(item: LineVariance) -> str:
    shown = _shown_variance(item)
    tone = "good" if shown > 0 else "bad" if shown < 0 else ""
    return f'<td class="n {tone}">{_number(shown)}</td>'


def _pl_table(result: RunResult) -> str:
    chart = standard_chart()
    month = {item.line_code: item for item in result.month_variances}
    ytd = {item.line_code: item for item in result.ytd_variances}
    word = period_word(result.config)
    rows = []
    for code in shown_codes(result, chart):
        line = chart.line(code)
        sign = line.natural_sign
        depth = len(chart.ancestors(code))
        percent = ytd[code].percent
        rows.append(
            f'<tr class="{"total" if line.is_total else ""}">'
            f'<td style="padding-left:{8 + 14 * depth}px">{escape(line.name)}</td>'
            f"<td class=n>{_number(month[code].actual * sign)}</td>"
            f"<td class=n>{_number(month[code].budget * sign)}</td>{_variance_cell(month[code])}"
            f"<td class=n>{_number(ytd[code].actual * sign)}</td>"
            f"<td class=n>{_number(ytd[code].budget * sign)}</td>{_variance_cell(ytd[code])}"
            f"<td class=n>{'' if percent is None else f'{-percent}%'}</td></tr>"
        )
    head = _cells(
        ["Line"]
        + [
            f'<span title="{t}">{t}</span>'
            for t in (f"{word} actual", f"{word} budget", f"{word} var")
        ]
        + ["YTD actual", "YTD budget", "YTD var", "YTD var %"],
        "th",
    )
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(rows)}</table></div>'


def _variance_chart(items: Sequence[LineVariance]) -> str:
    chart = standard_chart()
    by_line = {item.line_code: item for item in items}
    bars = [by_line[code] for code in COMMENTED_LINES if code in by_line]
    bars = [item for item in bars if item.actual != 0 or item.budget != 0]
    if not bars:
        return ""
    widest = max(abs(_shown_variance(item)) for item in bars) or Decimal(1)
    label_w, half, row_h = 210, 300, 26
    height = row_h * len(bars) + 10
    parts = [
        f'<svg viewBox="0 0 {label_w + 2 * half + 90} {height}" width="100%" role="img" '
        f'aria-label="Year-to-date variance by line">',
        f'<line x1="{label_w + half}" y1="0" x2="{label_w + half}" y2="{height}" '
        f'stroke="currentColor" stroke-opacity="0.35"/>',
    ]
    for index, item in enumerate(bars):
        shown = _shown_variance(item)
        width = float(abs(shown) / widest) * (half - 10)
        x = label_w + half if shown >= 0 else label_w + half - width
        y = 6 + index * row_h
        tone = "var(--good)" if shown >= 0 else "var(--bad)"
        name = escape(chart.line(item.line_code).name)
        parts.append(
            f'<text x="{label_w - 8}" y="{y + 14}" text-anchor="end">{name}</text>'
            f'<rect x="{x:.1f}" y="{y}" width="{max(width, 1):.1f}" height="18" rx="3" '
            f'fill="{tone}"><title>{name}: {_number(shown)}</title></rect>'
            f'<text x="{label_w + 2 * half + 86}" y="{y + 14}" text-anchor="end">'
            f"{_number(shown)}</text>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _statements(result: RunResult) -> Statements:
    if result.statements is None:
        raise ValueError("a blocked run has no statements to show")
    return result.statements


def _balance_sheet(result: RunResult) -> str:
    statements = _statements(result)
    chart = standard_chart()
    rows = []
    for line in chart.lines:
        amount = statements.balance_sheet.get(line.code, Decimal(0))
        if line.statement is not Statement.BS or (amount == 0 and not line.is_total):
            continue
        depth = len(chart.ancestors(line.code))
        rows.append(
            f'<tr class="{"total" if line.is_total else ""}">'
            f'<td style="padding-left:{8 + 14 * depth}px">{escape(line.name)}</td>'
            f"<td class=n>{_number(amount * line.natural_sign)}</td></tr>"
        )
    return f"<table><tr><th>Line</th><th class=n>Amount</th></tr>{''.join(rows)}</table>"


def _mapping_table(result: RunResult) -> str:
    rows = []
    for item in result.accounts:
        suggestion = item.suggestion
        rows.append(
            "<tr>"
            + _cells(
                escape(value)
                for value in (
                    item.ledger,
                    item.account_code,
                    item.account_name,
                    suggestion.line_code or "",
                    suggestion.band.value.replace("_", " "),
                    f"{suggestion.confidence:.2f}",
                    item.final_line or "unmapped",
                    item.source,
                )
            )
            + "</tr>"
        )
    head = _cells(
        ("Ledger", "Code", "Account", "Suggested", "Band", "Confidence", "Final", "Decided by"),
        "th",
    )
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(rows)}</table></div>'


def adjusted_lines(result: RunResult) -> tuple[Reconciled, ...]:
    """The reconciliation of each adjusted line, for an approved run."""
    return reconciliation(result.adjustment_effect(), _statements(result), standard_chart())


def _adjustments(result: RunResult) -> str:
    chart = standard_chart()
    recon = [
        "<tr>"
        + _cells(
            (
                escape(chart.line(item.line_code).name),
                *(f'<span class="n">{_number(v)}</span>' for v in amounts(item)),
            )
        )
        + "</tr>"
        for item in adjusted_lines(result)
    ]
    head = _cells(("Line", "Ledger", "Adjustments", "Reported"), "th")
    listed = [
        "<tr>"
        + _cells(
            escape(str(value))
            for value in (
                item.period,
                chart.line(item.line_code).name,
                _number(item.amount),
                item.reason,
                item.evidence,
                item.prepared_by,
                item.approved_by,
            )
        )
        + "</tr>"
        for item in result.adjustments
    ]
    items = _cells(
        ("Period", "Line", "Debit", "Reason", "Evidence", "Prepared by", "Approved by"), "th"
    )
    return (
        '<p class="muted">P&amp;L lines are year to date; balance sheet lines are at the '
        "reporting month. Adjustment amounts are debit positive.</p>"
        f'<div class="scroll"><table><tr>{head}</tr>{"".join(recon)}</table></div>'
        f'<div class="scroll"><table><tr>{items}</tr>{"".join(listed)}</table></div>'
    )


def amounts(item: Reconciled) -> tuple[Decimal, Decimal, Decimal]:
    return item.ledger, item.adjustment, item.reported


FINAL_IN_CAIRN: Final = "Whether this pack is approved as final, and by whom, is recorded in Cairn."


def passed_word(config: RunConfig) -> str:
    """The badge of a pack that passed validation. When ``approved_by`` approved only the
    mapping, the pack is approved later, in the web app, so it does not say "Approved"."""
    return "Approved" if config.approval == "run" else "Validated"


def people(config: RunConfig, between: str = " · ") -> str:
    approved = "approved by" if config.approval == "run" else "mapping approved by"
    return f"Prepared by {config.prepared_by}{between}{approved} {config.approved_by}"


def version_note(config: RunConfig) -> str:
    return f" · version {config.version}" if config.version > 1 else ""


def reworded(sentence: Sentence) -> str:
    """The note on a sentence a reviewer reworded, or nothing."""
    return "" if sentence.edited_by is None else f"Reworded in review by {sentence.edited_by}."


def _commentary(sentences: Sequence[Sentence]) -> str:
    items = "".join(
        f"<li>{escape(item.text)}"
        + (f' <span class="muted">{escape(reworded(item))}</span>' if item.edited_by else "")
        + "</li>"
        for item in sentences
    )
    return f'<ul class="comment">{items}</ul>'


def _files_table(result: RunResult) -> str:
    rows = [
        "<tr>"
        + _cells(
            escape(str(value))
            for value in (
                result.config.relative(loaded.spec.file),
                loaded.spec.ledger,
                loaded.kind.value.replace("_", " "),
                loaded.layout.value.replace("_", " "),
                loaded.row_count,
                len(loaded.rows),
                "locked" if loaded.spec.locked_sha256 else "",
            )
        )
        + "</tr>"
        for loaded in result.files
    ]
    head = _cells(("File", "Ledger", "Kind", "Layout", "Rows", "Amounts read", "Lock"), "th")
    return f'<div class="scroll"><table><tr>{head}</tr>{"".join(rows)}</table></div>'


def render_html(result: RunResult) -> str:
    """The management pack as one self-contained HTML page."""
    config = result.config
    period = period_name(config)
    status = (
        f'<span class="badge ok">{passed_word(config)}</span>'
        if result.approved
        else '<span class="badge blocked">Blocked</span>'
    )
    body = [
        f"<h1>{escape(config.company)}</h1>",
        f'<p class="muted">Management pack for {escape(period)}{version_note(config)} · year '
        f"to date from {escape(year_start(config))} · {status}</p>",
        f'<p class="muted">{escape(people(config))} · {escape(amounts_note(config))}</p>',
    ]
    if config.approval == "mapping":
        body.append(f'<p class="muted">{escape(FINAL_IN_CAIRN)}</p>')
    if config.self_reviewed:
        body.append(
            f'<p class="warn"><strong>{escape(self_review_line(config.self_reviewed))}</strong></p>'
        )
    if result.approved:
        body += [
            '<h2>Year to date</h2><div class="card">', _commentary(result.ytd_narrative),
            "</div>", f"<h2>{escape(period[0].upper() + period[1:])}</h2>", '<div class="card">',
            _commentary(result.month_narrative), "</div>",
            "<h2>Variance against budget, year to date</h2>",
            '<p class="muted">Positive is better than budget.</p>',
            _variance_chart(result.ytd_variances),
            "<h2>Profit and loss</h2>", _pl_table(result),
            f"<h2>Balance sheet at the end of {escape(month_name(config.reporting))}</h2>",
            _balance_sheet(result),
        ]  # fmt: skip
        if result.adjustments:
            body += ["<h2>Management adjustments</h2>", _adjustments(result)]
    else:
        body.append(
            "<p>This run is blocked. The figures are not shown until every blocking finding "
            "is fixed.</p>"
        )
    body += [
        "<h2>Validation findings</h2>", _findings_table(result.packs.findings),
        "<h2>Mapping review</h2>", _mapping_table(result),
        "<h2>Files read</h2>", _files_table(result),
    ]  # fmt: skip
    if config.waivers:
        rows = "".join(
            "<tr>" + _cells(escape(value) for value in row) + "</tr>" for row in waiver_rows(config)
        )
        body += [
            "<h2>Waivers of separation of duties</h2>",
            f'<div class="scroll"><table><tr>{_cells(WAIVER_HEADER, "th")}</tr>{rows}'
            "</table></div>",
        ]
    title = escape(f"{config.company} · {period}")
    return (
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><style>{_CSS}</style></head>"
        f"<body><main>{''.join(body)}</main></body></html>\n"
    )


def _put(sheet: Worksheet, row: int, values: Sequence[object]) -> None:
    for column, value in enumerate(values, start=1):
        if value is None:
            continue
        cell = sheet.cell(row=row, column=column)
        if isinstance(value, bool):
            cell.value = "yes" if value else "no"
            cell.data_type = "s"
        elif isinstance(value, Decimal | int):
            cell.value = value
        else:
            # A workbook cannot hold most control characters, so they become U+FFFD.
            cell.value = ILLEGAL_CHARACTERS_RE.sub("�", str(value))
            cell.data_type = "s"


def _sheet(
    book: Workbook, title: str, header: Sequence[str], rows: Iterable[Sequence[object]]
) -> None:
    sheet = book.create_sheet(title)
    _put(sheet, 1, header)
    for number, values in enumerate(rows, start=2):
        _put(sheet, number, values)


def pl_rows(result: RunResult) -> Iterable[Sequence[object]]:
    chart = standard_chart()
    month = {item.line_code: item for item in result.month_variances}
    ytd = {item.line_code: item for item in result.ytd_variances}
    for code in shown_codes(result, chart):
        sign = chart.line(code).natural_sign
        percent = ytd[code].percent
        yield (
            code, chart.line(code).name,
            month[code].actual * sign, month[code].budget * sign, _shown_variance(month[code]),
            ytd[code].actual * sign, ytd[code].budget * sign, _shown_variance(ytd[code]),
            None if percent is None else -percent,
        )  # fmt: skip


def _commentary_sheet(book: Workbook, result: RunResult) -> None:
    """The commentary, then its notes. A third column names the reviewer of each reworded
    sentence, when there is one."""
    config = result.config
    told = [("Year to date", item) for item in result.ytd_narrative] + [
        (period_name(config), item) for item in result.month_narrative
    ]
    notes = [amounts_note(config)]
    if config.self_reviewed:
        notes.append(self_review_line(config.self_reviewed))
    if any(item.edited_by for _, item in told):
        header: tuple[str, ...] = ("Section", "Sentence", "Reworded in review by")
        rows: list[tuple[str, ...]] = [
            (section, item.text, item.edited_by or "") for section, item in told
        ]
    else:
        header, rows = ("Section", "Sentence"), [(section, item.text) for section, item in told]
    _sheet(book, "Commentary", header, rows + [("Note", note) for note in notes])


def write_xlsx(result: RunResult, path: Path) -> None:
    """The pack's figures as a values-only workbook."""
    statements = _statements(result)
    chart = standard_chart()
    book = Workbook()
    default = book.active
    if default is not None:
        book.remove(default)
    book.properties.creator = "Cairn"
    book.properties.lastModifiedBy = "Cairn"
    book.properties.created = FIXED_DATE
    book.properties.modified = FIXED_DATE
    word = period_word(result.config)
    _sheet(
        book, "P&L",
        ("Line code", "Line", f"{word} actual", f"{word} budget", f"{word} variance",
         "YTD actual", "YTD budget", "YTD variance", "YTD variance %"),
        pl_rows(result),
    )  # fmt: skip
    _sheet(
        book,
        "Balance sheet",
        ("Line code", "Line", "Amount"),
        (
            (code, chart.line(code).name, amount * chart.line(code).natural_sign)
            for code, amount in statements.balance_sheet.items()
            if amount != 0 or chart.line(code).is_total
        ),
    )
    _commentary_sheet(book, result)
    _sheet(
        book, "Mapping",
        ("Ledger", "Account code", "Account name", "Suggested line", "Band", "Confidence",
         "Final line", "Decided by"),
        ((a.ledger, a.account_code, a.account_name, a.suggestion.line_code,
          a.suggestion.band.value, f"{a.suggestion.confidence:.2f}", a.final_line, a.source)
         for a in result.accounts),
    )  # fmt: skip
    if result.adjustments:
        _sheet(
            book, "Adjustments",
            ("Line code", "Line", "Ledger", "Adjustments", "Reported"),
            ((r.line_code, chart.line(r.line_code).name, *amounts(r))
             for r in adjusted_lines(result)),
        )  # fmt: skip
    _sheet(
        book, "Findings",
        ("Check", "Code", "Blocks", "Message", "Ledger", "Account code", "Entity", "Period",
         "Amount", "Line code"),
        ((f.check.value, f.code, f.blocks, f.message, f.ledger, f.account_code, f.entity,
          f.period, f.amount, f.line_code) for f in result.packs.findings),
    )  # fmt: skip
    if result.config.waivers:
        _sheet(book, "Waivers", WAIVER_HEADER, waiver_rows(result.config))
    raw = io.BytesIO()
    book.save(raw)
    path.write_bytes(_fixed_zip(raw.getvalue()))


def _fixed_zip(data: bytes) -> bytes:
    """The same workbook with every entry dated ``FIXED_DATE``, so its bytes are stable.

    Entries are stored, not deflated: deflate output depends on the zlib version, so the
    bytes would otherwise differ between machines.
    """
    fixed = io.BytesIO()
    stamp = FIXED_DATE.timetuple()[:6]
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(fixed, "w", zipfile.ZIP_STORED) as target,
    ):
        for info in source.infolist():
            entry = zipfile.ZipInfo(info.filename, stamp)
            entry.create_system = 3  # the same on every operating system
            entry.external_attr = 0o644 << 16
            content = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                # openpyxl stamps the time of saving here, whatever the properties say.
                content = _MODIFIED.sub(rb"\g<1>2026-01-01T00:00:00Z\g<2>", content)
            target.writestr(entry, content, compress_type=zipfile.ZIP_STORED)
    return fixed.getvalue()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def xlsx_hash(path: Path) -> str:
    """A hash of a workbook's sheets and cell values, which ignores when it was written."""
    book = load_workbook(path)
    digest = hashlib.sha256()
    for sheet in book.worksheets:
        digest.update(f"sheet\t{sheet.title}\n".encode())
        for row in sheet.iter_rows():
            for cell in row:
                if cell.value is not None:
                    digest.update(f"{cell.coordinate}\t{cell.data_type}\t{cell.value!r}\n".encode())
    return digest.hexdigest()
