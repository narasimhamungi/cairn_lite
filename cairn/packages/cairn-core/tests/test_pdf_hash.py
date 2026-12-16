"""Replay must not call a PDF different because another zlib compressed it."""

from __future__ import annotations

import zlib

from cairn_core.analysis.outputs import pdf_hash


def _pdf(text: bytes, level: int) -> bytes:
    stream = zlib.compress(text, level)
    head = f"%PDF-1.3\n1 0 obj\n<</Length {len(stream)}>>\nstream\n".encode()
    body = head + stream + b"\nendstream\nendobj"
    ident = f"<{level:032X}>".encode()
    return (
        body
        + b"\nxref\n0 1\n0000000000 65535 f \ntrailer\n<</ID ["
        + ident
        + ident
        + f"]>>\nstartxref\n{len(body)}\n%%EOF".encode()
    )


def test_the_same_text_compressed_differently_hashes_the_same() -> None:
    text = b"Revenue was below budget. " * 200
    assert _pdf(text, 1) != _pdf(text, 9)
    assert pdf_hash(_pdf(text, 1)) == pdf_hash(_pdf(text, 9))


def test_different_text_hashes_differently() -> None:
    assert pdf_hash(_pdf(b"profit 100", 9)) != pdf_hash(_pdf(b"profit 900", 9))
