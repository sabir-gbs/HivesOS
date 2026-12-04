# SPDX-License-Identifier: AGPL-3.0-or-later
"""Content remediation checks: HIVESOS.md section 8 (content), runtime eval RT-14.

A remediation writer applies approved fixes while keeping the author's voice, and the verifier checks again every claim the fix made or changed.
Two checks hold that to the letter:
- `remediation_problems`: every sentence nobody flagged survives unchanged and in order, and the fix adds at most one sentence for each sentence it
  was asked to replace. Anything else is drift (`voice-changed:<n>`, the number of the sentence in the draft) or an unrequested addition.
- `claims_to_recheck`: a claim that is new or changed since the audited draft is checked again. A claim that did not change keeps its earlier check.

Known limits (shortcuts), each with its upgrade path:
- A sentence ends at a full stop, a question mark or an exclamation mark followed by space. An abbreviation such as "e.g. x" splits early, which only
  makes the check stricter about that text. Upgrade: a sentence splitter that knows the abbreviations of the language.
- Voice is whole sentences kept byte for byte. It cannot tell a harmless fix inside a flagged sentence from a change of tone. That reading is the
  verifier agent's. Upgrade: record the verifier's reading of each replaced sentence as evidence.
"""
from __future__ import annotations

import re
from typing import Any, Collection, Mapping, Sequence


def sentences(text: str) -> list[str]:
    if not isinstance(text, str):
        raise ValueError("a text is required")
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def remediation_problems(before: str, after: str, flagged: Collection[int]) -> list[str]:
    """Every way `after` goes beyond fixing the `flagged` sentences (numbers from 0) of `before`: drift in the order of the draft, then an addition."""
    old, new = sentences(before), sentences(after)
    if not isinstance(flagged, (set, frozenset, list, tuple)) or any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(old) for i in flagged):
        raise ValueError("flagged is a collection of sentence numbers of the draft")
    marks = set(flagged)
    used = [False] * len(new)
    problems: list[str] = []
    at = 0
    for number, sentence in enumerate(old):
        if number in marks:
            continue
        try:
            found = new.index(sentence, at)
        except ValueError:
            problems.append(f"voice-changed:{number}")
            continue
        used[found], at = True, found + 1
    drifted = len(problems)
    if used.count(False) > len(marks) + drifted:  # a drifted sentence stands where its replacement is, and is already reported
        problems.append("unrequested-addition")
    return problems


def _by_id(rows: Sequence[Mapping[str, Any]], what: str) -> dict[str, Mapping[str, Any]]:
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f"{what} claims must be a list of rows")
    found: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("claim_id"), str) or row["claim_id"] in found:
            raise ValueError(f"{what} claims need one row per claim id")
        found[row["claim_id"]] = row
    return found


def claims_to_recheck(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]]) -> list[str]:
    """The ids of the claims in `after` that are new or differ from the audited `before`, sorted. The rest keep their earlier check."""
    old, new = _by_id(before, "the audited"), _by_id(after, "the corrected")
    return sorted(claim_id for claim_id, row in new.items() if old.get(claim_id) != row)
