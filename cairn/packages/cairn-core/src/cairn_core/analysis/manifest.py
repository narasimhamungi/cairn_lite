"""The run manifest and replay.

A manifest records what a run read and wrote: a SHA-256 for every input file, a fingerprint
of the code that ran, and a hash for every output. It holds paths relative to the dataset
folder and no times, so two runs of the same inputs and code give the same manifest.
``replay`` runs the folder again and reports every difference.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from importlib import metadata, resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Final

from cairn_core.analysis.config import RUN_FILE, RunConfig
from cairn_core.analysis.outputs import output_hash, write_outputs
from cairn_core.analysis.pipeline import RunResult, run_folder

MANIFEST: Final = "manifest.json"
_CODE: Final = (
    ("cairn_calc", ""),
    ("cairn_adapters", ""),
    ("cairn_core", "analysis"),
    ("cairn_core", "mapping"),
    ("cairn_core", "data"),
)
_CODE_SUFFIXES: Final = (".py", ".csv")


def _files(root: Traversable, prefix: str) -> list[tuple[str, Traversable]]:
    found = []
    for item in root.iterdir():
        name = f"{prefix}/{item.name}"
        if item.is_dir():
            if item.name != "__pycache__":
                found += _files(item, name)
        elif item.name.endswith(_CODE_SUFFIXES):
            found.append((name, item))
    return found


def code_fingerprint() -> str:
    """A SHA-256 over the source and data files whose behaviour decides a run's figures."""
    digest = sha256()
    files: list[tuple[str, Traversable]] = []
    for package, sub in _CODE:
        root = resources.files(package)
        files += _files(root / sub if sub else root, f"{package}/{sub}".rstrip("/"))
    for name, item in sorted(files, key=lambda pair: pair[0]):
        # Line endings depend on the checkout, not on the code.
        content = item.read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{name}\n{len(content)}\n".encode())
        digest.update(content)
    return digest.hexdigest()


def input_files(config: RunConfig) -> tuple[Path, ...]:
    """Every file the run reads, in a fixed order."""
    files = [config.folder / RUN_FILE, *(spec.file for spec in config.actuals)]
    files += [*(spec.file for spec in config.budgets), config.decisions]
    files += [
        path
        for path in (
            config.prior,
            config.rules,
            config.closing,
            config.adjustments,
            config.management,
            config.previous,
        )
        if path
    ]
    return tuple(dict.fromkeys(files))


def _version() -> str:
    try:
        return metadata.version("cairn-core")
    except metadata.PackageNotFoundError:  # pragma: no cover - only outside an install
        return "unknown"


def input_hashes(config: RunConfig) -> dict[str, str]:
    return {
        config.relative(path): sha256(path.read_bytes()).hexdigest() for path in input_files(config)
    }


def build_manifest(result: RunResult, outputs: Mapping[str, str]) -> dict[str, object]:
    return {
        "cairn_core": _version(),
        "code": code_fingerprint(),
        "approved": result.approved,
        "inputs": input_hashes(result.config),
        "outputs": dict(sorted(outputs.items())),
    }


def manifest_bytes(manifest: Mapping[str, object]) -> bytes:
    return (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")


def run_and_record(folder: Path, out: Path) -> tuple[RunResult, dict[str, object]]:
    """Run a folder, write its outputs and manifest into ``out``, and return both."""
    result = run_folder(folder)
    # The manifest goes last, so a run that fails partway leaves none behind to replay.
    (out / MANIFEST).unlink(missing_ok=True)
    manifest = build_manifest(result, write_outputs(result, out))
    (out / MANIFEST).write_bytes(manifest_bytes(manifest))
    return result, manifest


@dataclass(frozen=True, slots=True)
class ReplayResult:
    identical: bool
    differences: tuple[str, ...]


def _recorded(out: Path) -> dict[str, object]:
    try:
        recorded = json.loads((out / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return recorded if isinstance(recorded, dict) else {}


def _compare(kind: str, before: object, after: Mapping[str, str]) -> list[str]:
    old = before if isinstance(before, dict) else {}
    found = [
        f"{kind} changed: {name}"
        for name in sorted(after)
        if name in old and old[name] != after[name]
    ]
    found += [f"{kind} added: {name}" for name in sorted(after) if name not in old]
    found += [f"{kind} removed: {name}" for name in sorted(old) if name not in after]
    return found


def replay(folder: Path, out: Path) -> ReplayResult:
    """Run ``folder`` again and compare it with the run recorded in ``out``."""
    recorded = _recorded(out)
    if not recorded:
        return ReplayResult(False, (f"no manifest: {MANIFEST}",))
    with tempfile.TemporaryDirectory() as scratch:
        result = run_folder(folder)
        outputs = write_outputs(result, Path(scratch))
    differences = _compare("input", recorded.get("inputs"), input_hashes(result.config))
    if recorded.get("code") != code_fingerprint():
        differences.append("code changed")
    old_outputs = recorded.get("outputs")
    old = old_outputs if isinstance(old_outputs, dict) else {}
    for name in sorted(set(outputs) | set(old)):
        on_disk = output_hash(out / name) if (out / name).is_file() else None
        if outputs.get(name) != old.get(name) or on_disk != old.get(name):
            differences.append(f"output differs: {name}")
    return ReplayResult(not differences, tuple(differences))


__all__ = [
    "MANIFEST",
    "ReplayResult",
    "build_manifest",
    "code_fingerprint",
    "replay",
    "run_and_record",
]
