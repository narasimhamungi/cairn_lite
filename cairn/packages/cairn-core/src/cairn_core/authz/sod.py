"""The separation-of-duties rules a small company can waive, and the label a waiver leaves on
outputs (08 section 9.3).

A waiver lets one person do both parts of a check that someone else would otherwise do, and
only when nobody else in the company could. Every output it touches says so, in the words 08
section 9.3 fixes. This module holds no state and does no I/O, so the analysis can use it too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final

# The rules R1-lite enforces, which a company may waive, with what each one asks.
RULES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "SOD-02": "The preparer of a pack cannot approve it.",
        "SOD-03": "The author of a mapping cannot approve it.",
        "SOD-07": (
            "A grant of the Reviewer or Approver role takes effect only when a third person "
            "confirms it, and nobody grants a role to themselves."
        ),
    }
)
WAIVABLE: Final = frozenset(RULES)
# 08 section 9.3: these can never be waived.
NEVER_WAIVED: Final = frozenset({"SOD-04", "SOD-09"})


def waiver_problem(rule: str) -> str | None:
    """Why ``rule`` cannot be waived, or None if it can."""
    if rule in WAIVABLE:
        return None
    if rule in NEVER_WAIVED:
        return f"{rule} can never be waived."
    return f"{rule} is not a rule a company can waive. Those are {', '.join(sorted(WAIVABLE))}."


def self_review_line(rules: Iterable[str]) -> str:
    """The cover line on every output a waiver touches (08 section 9.3)."""
    return "Self-reviewed: segregation of duties not met for " + ", ".join(sorted(set(rules)))
