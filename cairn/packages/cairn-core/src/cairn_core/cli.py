"""The ``cairn`` command.

- ``cairn run DATASET --out DIR`` runs a dataset folder and writes the pack, results and
  manifest. It exits 0 when the run is approved, 2 when validation blocks it, and 1 when the
  folder cannot be run at all.
- ``cairn replay DATASET OUT`` runs the folder again and exits 0 when everything matches the
  recorded run and 3 when anything differs.
- ``cairn lock DATASET`` prints each budget's ``locked_sha256`` line, to add to the budget's
  table in ``run.toml`` once the budget is approved.
- ``cairn serve`` opens the upload page on this computer.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from cairn_core.analysis.config import ConfigError, load_config
from cairn_core.analysis.controls import file_sha256
from cairn_core.analysis.manifest import replay, run_and_record
from cairn_core.analysis.review import ReviewError
from cairn_core.mapping.suggest import MappingError
from cairn_core.serve import serve

APPROVED: Final = 0
ERROR: Final = 1
BLOCKED: Final = 2
DIFFERS: Final = 3


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cairn", description="Run a Cairn dataset folder.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run a dataset and write its management pack")
    run.add_argument("dataset", type=Path, help="the folder that holds run.toml")
    run.add_argument("--out", type=Path, required=True, help="where to write the outputs")
    again = commands.add_parser("replay", help="run a dataset again and compare with a run")
    again.add_argument("dataset", type=Path)
    again.add_argument("out", type=Path, help="the folder a previous run wrote")
    lock = commands.add_parser("lock", help="print the lines that lock each budget")
    lock.add_argument("dataset", type=Path)
    web = commands.add_parser("serve", help="open the upload page on this computer")
    web.add_argument("--port", type=int, default=8000)
    return parser


def _lock(dataset: Path) -> int:
    config = load_config(dataset)
    if not config.budgets:
        print("error: the run file names no budget to lock", file=sys.stderr)
        return ERROR
    for spec in config.budgets:
        digest = file_sha256(spec.file)
        state = (
            "already locked to this file" if spec.locked_sha256 == digest
            else "changed since it was locked" if spec.locked_sha256
            else "not locked"
        )  # fmt: skip
        print(f'{config.relative(spec.file)} ({state}): locked_sha256 = "{digest}"')
    return APPROVED


def _run(dataset: Path, out: Path) -> int:
    result, _ = run_and_record(dataset, out)
    blocking = sum(1 for item in result.packs.findings if item.blocks)
    warnings = len(result.packs.findings) - blocking
    if result.approved:
        print(f"approved: {out / 'pack.html'} ({warnings} warnings)")
        return APPROVED
    print(f"blocked: {blocking} blocking findings, {warnings} warnings, see {out / 'pack.html'}")
    return BLOCKED


def _replay(dataset: Path, out: Path) -> int:
    outcome = replay(dataset, out)
    if outcome.identical:
        print("identical: inputs, code and outputs match the recorded run")
        return APPROVED
    for difference in outcome.differences:
        print(difference)
    return DIFFERS


def _dispatch(arguments: argparse.Namespace) -> int:
    command = arguments.command
    if command == "run":
        return _run(arguments.dataset, arguments.out)
    if command == "serve":
        serve(arguments.port)
        return APPROVED
    if command == "lock":
        return _lock(arguments.dataset)
    return _replay(arguments.dataset, arguments.out)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    try:
        return _dispatch(arguments)
    except (ConfigError, ReviewError, MappingError) as error:
        print(f"error: {error}", file=sys.stderr)
        return ERROR
    except OSError as error:
        print(f"error: {error.filename or 'a file'}: {error.strerror or error}", file=sys.stderr)
        return ERROR


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
