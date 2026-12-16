"""Detect a file's type from its content, never its extension (08 section 12)."""

from __future__ import annotations

import codecs
import zipfile
from pathlib import Path

from cairn_adapters.contract import FileType

_SNIFF_BYTES = 8192
_OLE2_SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
_ZIP_SIGNATURE = b"PK\x03\x04"
_BINARY_SIGNATURES = (b"%PDF", b"MZ", b"\x7fELF", b"\x1f\x8b", b"Rar!", b"7z\xbc\xaf")
_TEXT_BOMS = (codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def _is_workbook(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except zipfile.BadZipFile:
        return False
    return "[Content_Types].xml" in names and any(n.startswith("xl/") for n in names)


def detect_file_type(path: Path) -> FileType:
    try:
        with path.open("rb") as handle:
            head = handle.read(_SNIFF_BYTES)
    except OSError:
        return FileType.MISSING
    if not head:
        return FileType.EMPTY
    if head.startswith(_OLE2_SIGNATURE):
        return FileType.LEGACY_XLS
    if head.startswith(_ZIP_SIGNATURE):
        return FileType.XLSX if _is_workbook(path) else FileType.UNSUPPORTED
    if head.startswith(_TEXT_BOMS):
        return FileType.CSV
    if head.startswith(_BINARY_SIGNATURES) or b"\x00" in head:
        return FileType.UNSUPPORTED
    return FileType.CSV
