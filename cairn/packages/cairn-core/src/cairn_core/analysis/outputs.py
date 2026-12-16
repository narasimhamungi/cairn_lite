"""Writing a run's outputs into a folder.

``results.json`` and ``pack.html`` are always written. An approved run also writes
``pack.xlsx``, ``pack.pdf`` and ``mapping.csv``, the accounts in the prior-mapping format to
name as next period's ``review.prior``. A blocked run removes those three, so no figures from
an earlier run are left beside a blocked pack.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zlib
from pathlib import Path
from typing import Final

from cairn_core.analysis.pdf import PACK_PDF, render_pdf
from cairn_core.analysis.pipeline import RunResult, results_document
from cairn_core.analysis.render import (
    PACK_HTML,
    PACK_XLSX,
    RESULTS,
    render_html,
    sha256,
    write_xlsx,
    xlsx_hash,
)
from cairn_core.analysis.tables import spreadsheet_safe

MAPPING_CSV: Final = "mapping.csv"
APPROVED_ONLY: Final = (PACK_XLSX, PACK_PDF, MAPPING_CSV)


_PDF_STREAM: Final = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
_PDF_VARIES: Final = re.compile(
    rb"/Length \d+|/ID \[[^\]]*\]|\nxref\n.*?(?=trailer)|startxref\s+\d+", re.DOTALL
)


def results_json(result: RunResult) -> bytes:
    text = json.dumps(results_document(result), sort_keys=True, indent=2, ensure_ascii=False)
    return (text + "\n").encode("utf-8")


def output_hash(path: Path) -> str:
    """The hash replay compares for one output file."""
    if path.suffix == ".pdf":
        return pdf_hash(path.read_bytes())
    return xlsx_hash(path) if path.suffix == ".xlsx" else sha256(path.read_bytes())


def pdf_hash(data: bytes) -> str:
    """The hash of what a PDF says, not of how it was compressed.

    zlib builds compress the same bytes differently, which also moves every offset, length
    and the file ID. So streams are hashed unpacked, and those figures are left out.
    """
    parts = _PDF_STREAM.split(data)
    for at, part in enumerate(parts):
        if at % 2:
            try:
                parts[at] = zlib.decompress(part)
            except zlib.error:
                continue
        else:
            parts[at] = _PDF_VARIES.sub(b"", part)
    return sha256(b"".join(parts))


def mapping_csv(result: RunResult) -> bytes:
    """Every mapped account in the prior-mapping format, to name as next period's prior."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(("ledger", "account_code", "account_name", "line_code"))
    writer.writerows(
        (
            spreadsheet_safe(item.ledger),
            spreadsheet_safe(item.account_code),
            spreadsheet_safe(item.account_name),
            item.final_line,
        )
        for item in result.accounts
        if item.final_line is not None
    )
    return buffer.getvalue().encode("utf-8")


def write_outputs(result: RunResult, out: Path) -> dict[str, str]:
    """Write the outputs into ``out`` and return each one's hash, by file name."""
    out.mkdir(parents=True, exist_ok=True)
    (out / RESULTS).write_bytes(results_json(result))
    (out / PACK_HTML).write_bytes(render_html(result).encode("utf-8"))
    if result.approved:
        write_xlsx(result, out / PACK_XLSX)
        (out / PACK_PDF).write_bytes(render_pdf(result))
        (out / MAPPING_CSV).write_bytes(mapping_csv(result))
    else:
        for name in APPROVED_ONLY:
            (out / name).unlink(missing_ok=True)
    names = [RESULTS, PACK_HTML, *(APPROVED_ONLY if result.approved else ())]
    return {name: output_hash(out / name) for name in names}
