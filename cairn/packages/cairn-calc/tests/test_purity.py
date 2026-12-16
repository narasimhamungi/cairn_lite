"""06 section 2.1: cairn_calc is pure. No I/O, clock or global randomness.

import-linter forbids network and database packages. This catches what it cannot see:
standard-library clock and random use, and numpy's module-level random functions.
"""

import ast
from pathlib import Path

import pytest

import cairn_calc

SOURCE_ROOT = Path(cairn_calc.__file__).parent
SOURCES = sorted(SOURCE_ROOT.rglob("*.py"))

FORBIDDEN_IMPORTS = {
    "random",
    "time",
    "os",
    "sys",
    "socket",
    "subprocess",
    "secrets",
    "uuid",
    "logging",
    "pathlib",
    "tempfile",
    "shutil",
    "urllib",
    "http",
    "sqlite3",
    "importlib",
    "pickle",
}
FORBIDDEN_CALLS = {
    "now",
    "utcnow",
    "today",
    "open",
    "print",
    "input",
    "eval",
    "exec",
    "compile",
    "__import__",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
}
ALLOWED_NUMPY_RANDOM = {"default_rng", "Generator"}


def violations(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [a.name for a in node.names if a.name.split(".")[0] in FORBIDDEN_IMPORTS]
            found += [a.name for a in node.names if a.name == "numpy.random"]
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in FORBIDDEN_IMPORTS:
                found.append(node.module or "")
            if node.module == "numpy" and any(a.name == "random" for a in node.names):
                found.append("numpy.random")
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in FORBIDDEN_CALLS:
                found.append(f"call to {name}()")
            if name == "default_rng" and not node.args and not node.keywords:
                found.append("unseeded default_rng()")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute):
            inner = node.value
            is_np_random = (
                inner.attr == "random"
                and isinstance(inner.value, ast.Name)
                and inner.value.id in {"np", "numpy"}
            )
            if is_np_random and node.attr not in ALLOWED_NUMPY_RANDOM:
                found.append(f"np.random.{node.attr}")
    return found


def test_the_scan_covers_the_package():
    assert len(SOURCES) >= 2


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(SOURCE_ROOT)))
def test_no_impure_constructs(path):
    assert violations(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("import random", "random"),
        ("from time import sleep", "time"),
        ("import datetime\ndatetime.datetime.now()", "call to now()"),
        ("from datetime import date\ndate.today()", "call to today()"),
        ("import numpy as np\nnp.random.shuffle([])", "np.random.shuffle"),
        ("import numpy as np\nnp.random.seed(1)", "np.random.seed"),
        ("open('x')", "call to open()"),
        ("import numpy as np\nnp.random.default_rng()", "unseeded default_rng()"),
        ("from numpy import random", "numpy.random"),
        ("import numpy.random as npr", "numpy.random"),
        ("from pathlib import Path\nPath('x').read_text()", "pathlib"),
        ("Path('x').read_text()", "call to read_text()"),
        ("__import__('os')", "call to __import__()"),
        ("import importlib", "importlib"),
        ("import sys\nsys.stdout.write('x')", "sys"),
        ("import tempfile", "tempfile"),
        ("import urllib.request", "urllib.request"),
        ("import sqlite3", "sqlite3"),
    ],
)
def test_the_scan_itself_catches_each_forbidden_construct(snippet, expected):
    assert expected in violations(snippet)


def test_the_scan_allows_an_explicitly_seeded_generator():
    assert violations("import numpy as np\nrng = np.random.default_rng(7)") == []
