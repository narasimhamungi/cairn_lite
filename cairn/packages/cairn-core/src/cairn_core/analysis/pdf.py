"""The management pack as a PDF: ``pack.pdf``.

The PDF carries what a reader prints or files: the commentary, the P&L against budget, the
balance sheet, any management adjustments and the validation findings. The mapping review
stays in ``pack.html`` and ``pack.xlsx``, where it can be filtered.

The file is deterministic: it carries a fixed creation date, so the same run gives the same
bytes. It uses the PDF core fonts, which hold Latin-1 only, so any other character in a name
is shown as ``?``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC
from decimal import Decimal
from typing import Final

from fpdf import FPDF, XPos, YPos

from cairn_core.analysis.commentary import Sentence
from cairn_core.analysis.packs import PackFinding
from cairn_core.analysis.pipeline import RunResult, standard_chart
from cairn_core.analysis.render import (
    FINAL_IN_CAIRN,
    FIXED_DATE,
    WAIVER_HEADER,
    _number,
    adjusted_lines,
    amounts,
    amounts_note,
    month_name,
    passed_word,
    people,
    period_name,
    period_word,
    pl_rows,
    reworded,
    waiver_rows,
    year_start,
)
from cairn_core.authz.sod import self_review_line
from cairn_core.mapping.chart import StandardChart, Statement

PACK_PDF: Final = "pack.pdf"
_FONT: Final = "helvetica"
_LEFT: Final = "LEFT"
_RIGHT: Final = "RIGHT"


def _latin(value: object) -> str:
    return str(value).encode("latin-1", "replace").decode("latin-1")


def _shown(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return _number(value) if isinstance(value, Decimal) else _latin(value)


class _Pack:
    def __init__(self, title: str) -> None:
        self.pdf = FPDF(orientation="landscape", format="A4")
        self.pdf.set_creation_date(FIXED_DATE.replace(tzinfo=UTC))
        self.pdf.set_title(_latin(title))
        self.pdf.set_creator("Cairn")
        self.pdf.set_auto_page_break(auto=True, margin=12)
        self.pdf.add_page()

    def heading(self, text: str, size: int = 13) -> None:
        self.pdf.set_font(_FONT, style="B", size=size)
        self.pdf.ln(2)
        self.pdf.multi_cell(0, size * 0.5, _latin(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.pdf.ln(1)

    def paragraph(self, text: str) -> None:
        self.pdf.set_font(_FONT, size=9)
        self.pdf.multi_cell(0, 4.5, _latin(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def bullets(self, sentences: Iterable[str]) -> None:
        for sentence in sentences:
            self.paragraph(f"- {sentence}")

    def table(
        self,
        header: Sequence[str],
        rows: Iterable[Sequence[object]],
        widths: Sequence[float],
        numeric: frozenset[int] = frozenset(),
    ) -> None:
        self.pdf.set_font(_FONT, size=8)
        with self.pdf.table(col_widths=tuple(widths), line_height=4.2) as table:
            for values in (header, *rows):
                row = table.row()
                for index, value in enumerate(values):
                    align = _RIGHT if index in numeric else _LEFT
                    row.cell(_shown(value), align=align)
        self.pdf.ln(2)

    def output(self) -> bytes:
        return bytes(self.pdf.output())


def _indented(chart: StandardChart, code: str) -> str:
    """A line's name, indented by its depth in the chart."""
    return "    " * len(chart.ancestors(code)) + chart.line(code).name


def _told(sentences: Iterable[Sentence]) -> list[str]:
    """Each sentence, with its note when a reviewer reworded it."""
    return [
        f"{item.text} ({reworded(item)})" if item.edited_by else item.text for item in sentences
    ]


def _figures(pack: _Pack, result: RunResult) -> None:
    config, chart = result.config, standard_chart()
    period = period_name(config)
    pack.heading("Year to date")
    pack.bullets(_told(result.ytd_narrative))
    pack.heading(period[0].upper() + period[1:])
    pack.bullets(_told(result.month_narrative))
    word = period_word(config)
    pack.heading("Profit and loss")
    pack.table(
        ("Line", f"{word} actual", f"{word} budget", f"{word} var", "YTD actual",
         "YTD budget", "YTD var", "YTD var %"),
        ((_indented(chart, str(row[0])), *row[2:8], "" if row[8] is None else f"{row[8]}%")
         for row in pl_rows(result)),
        (60, 18, 18, 18, 18, 18, 18, 14),
        frozenset(range(1, 8)),
    )  # fmt: skip
    statements = result.statements
    if statements is None:
        return
    pack.heading(f"Balance sheet at the end of {month_name(config.reporting)}")
    pack.table(
        ("Line", "Amount"),
        (
            (_indented(chart, line.code), statements.balance_sheet[line.code] * line.natural_sign)
            for line in chart.lines
            if line.statement is Statement.BS
            and (line.is_total or statements.balance_sheet[line.code] != 0)
        ),
        (80, 20),
        frozenset({1}),
    )  # fmt: skip
    if result.adjustments:
        pack.heading("Management adjustments")
        pack.paragraph(
            "P&L lines are year to date; balance sheet lines are at the reporting month."
        )
        pack.table(
            ("Line", "Ledger", "Adjustments", "Reported"),
            ((chart.line(r.line_code).name, *amounts(r)) for r in adjusted_lines(result)),
            (60, 20, 20, 20),
            frozenset({1, 2, 3}),
        )


def _where(item: PackFinding) -> str:
    places = (
        ("ledger", item.ledger),
        ("account", item.account_code),
        ("line", item.line_code),
        ("period", item.period),
        ("row", item.row),
    )
    return ", ".join(f"{label} {value}" for label, value in places if value is not None)


def render_pdf(result: RunResult) -> bytes:
    """The management pack as PDF bytes."""
    config = result.config
    period = period_name(config)
    pack = _Pack(f"{config.company} - {period}")
    pack.heading(config.company, size=16)
    status = passed_word(config) if result.approved else "Blocked"
    version = f" Version {config.version}." if config.version > 1 else ""
    final = f" {FINAL_IN_CAIRN}" if config.approval == "mapping" else ""
    pack.paragraph(
        f"Management pack for {period}.{version} Year to date from {year_start(config)}. "
        f"{status}. {people(config, ', ')}. {amounts_note(config)}{final}"
    )
    if config.self_reviewed:
        pack.heading(self_review_line(config.self_reviewed), size=11)
    if result.approved:
        _figures(pack, result)
    else:
        pack.paragraph(
            "This run is blocked. The figures are not shown until every blocking finding is fixed."
        )
    pack.heading("Validation findings")
    findings = result.packs.findings
    if not findings:
        pack.paragraph("No findings.")
    else:
        pack.table(
            ("Level", "Check", "Finding", "Where", "Amount"),
            (
                (
                    "blocks" if item.blocks else "warning",
                    item.check.value,
                    item.message,
                    _where(item),
                    item.amount,
                )
                for item in findings
            ),
            (14, 22, 60, 40, 16),
            frozenset({4}),
        )
    if config.waivers:
        pack.heading("Waivers of separation of duties")
        pack.table(WAIVER_HEADER, waiver_rows(config), (14, 44, 50, 24, 20, 24))
    pack.paragraph("The mapping review is in pack.html and pack.xlsx.")
    return pack.output()
