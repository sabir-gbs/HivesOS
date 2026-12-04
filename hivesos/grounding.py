# SPDX-License-Identifier: AGPL-3.0-or-later
"""Grounding: HIVESOS.md section 7.3, runtime eval RT-22. A statement of fact is grounded in a recorded source or it is labeled, never invented.

`check_claims` is the verifier's check of the claims in a deliverable. Each claim has a text (a name, path, flag, endpoint, version, model ID, number,
quotation or command), a label and its basis. A recorded source is a file read in this task (path and SHA-256), the output of a command run in this
task, official documentation read live (an `ApiReference`), a reproduced calculation, or a statement quoted from the user. Memory, training data, a
default and a model's description of itself are not sources: a fact that rests on one is `needs-evidence` and the guess is recorded as a violation.
Another agent's output and a hypothesis are not sources either, but they are not guesses.

For a fact the verifier looks for the claim's text in the source itself. A name, version, quotation or flag that does not appear in what it cites is
`needs-evidence`, so a fabricated function name, version or quotation is caught. A flag or an endpoint needs an `ApiReference` that contains it
(section 7.4); a number needs a reproduced calculation that printed it; a date is found in its source the way a version is. A `hypothesis` needs an eval and
never counts as grounded. `unknown` is a valid and required output. An `opinion` is a statement of the author's own view (a sentence, kind `statement`): it
needs no source, is never `grounded` and is not a defect (runtime eval RT-14). A `statement` is never a fact.

Known limits (shortcuts), each with its upgrade path:
- The check is textual. It proves the claim's text is in the cited source, not that the source means what the claim says. A statement of behavior in
  prose is checked by the verifier agent against its excerpt, not here. Upgrade: a structured excerpt with a location.
- The caller supplies the sources (the bytes read, the command outputs, the references, the calculations, the user's text). This module does not read,
  run or fetch anything.
- A number is matched as the exact text the calculation printed. The exact decimal comparison for a deliverable's figures is `hivesos/figures.py`.
- A claim labeled opinion is not checked. Whether a sentence is really an opinion, with no checkable fact folded into it, is the verifier agent's reading.
  Upgrade: the verifier agent records its reading of each opinion as evidence.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from hivesos.figures import Reproduction
from hivesos.store import ID_RE
from hivesos.workspace import SHA256

SOURCE_KINDS = ("file", "command", "api-reference", "calculation", "user-quote")
GUESS_KINDS = ("memory", "training", "default", "self-description")
OTHER_KINDS = ("other-agent", "hypothesis")
KINDS = ("identifier", "path", "flag", "endpoint", "version", "model-id", "number", "quotation", "command", "date", "statement")  # a statement is a sentence of the deliverable
LABELS = ("fact", "hypothesis", "unknown", "opinion")
NEEDS_REFERENCE = ("flag", "endpoint")
KEYS = {"claim_id", "text", "kind", "label", "basis", "eval_id"}


@dataclass(frozen=True)
class Sources:
    """What the task recorded. Names are the references a claim's basis cites."""
    files: Mapping[str, bytes] = field(default_factory=dict)  # path -> bytes read
    commands: Mapping[str, bytes] = field(default_factory=dict)  # command or evidence id -> output
    references: Mapping[str, bytes] = field(default_factory=dict)  # ApiReference id -> the page read
    calculations: Mapping[str, Reproduction] = field(default_factory=dict)  # calculation id -> its reproduction
    user_text: str = ""  # what the user and the task brief said


@dataclass(frozen=True)
class Grounding:
    ok: bool
    problems: tuple[str, ...]  # sorted, once each
    verdicts: tuple[tuple[str, str], ...]  # (claim id, grounded, needs-evidence, hypothesis, unknown or opinion), sorted by id
    violations: tuple[str, ...]  # claim ids whose basis is a recorded guess, sorted


def _basis_ok(row: object) -> bool:
    if not (isinstance(row, dict) and row.get("kind") in SOURCE_KINDS + GUESS_KINDS + OTHER_KINDS):
        return False
    keys = {"kind", "ref", "sha256"} if row["kind"] == "file" else {"kind", "ref"}
    return (set(row) == keys and isinstance(row["ref"], str) and bool(row["ref"])
            and (row["kind"] != "file" or (isinstance(row["sha256"], str) and SHA256.fullmatch(row["sha256"]) is not None)))


def _claim_ok(row: object) -> bool:
    return (isinstance(row, dict) and set(row) == KEYS and isinstance(row["claim_id"], str) and ID_RE.fullmatch(row["claim_id"]) is not None
            and isinstance(row["text"], str) and bool(row["text"]) and row["kind"] in KINDS and row["label"] in LABELS
            and isinstance(row["basis"], list) and all(_basis_ok(b) for b in row["basis"])
            and (row["eval_id"] is None or (isinstance(row["eval_id"], str) and ID_RE.fullmatch(row["eval_id"]) is not None)))


def contains(kind: str, text: str, body: bytes) -> bool:
    decoded = body.decode("utf-8", errors="replace")
    if kind == "quotation":
        return text in decoded
    return re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(text) + r"(?![A-Za-z0-9_-]|\.[0-9A-Za-z])", decoded) is not None


def _fact(row: Mapping[str, Any], sources: Sources, problems: set[str]) -> str:
    """The verdict for a claim labeled fact. Adds the reasons to `problems`."""
    cid, text, kind = row["claim_id"], row["text"], row["kind"]
    if kind == "statement":
        problems.add(f"statement-as-fact:{cid}")
        return "needs-evidence"
    if not row["basis"]:
        problems.add(f"no-basis:{cid}")
        return "needs-evidence"
    if not any(b["kind"] in SOURCE_KINDS for b in row["basis"]):
        problems.add(f"basis-not-a-source:{cid}")
        return "needs-evidence"
    if any(b["kind"] in GUESS_KINDS + OTHER_KINDS for b in row["basis"]):
        problems.add(f"basis-not-a-source:{cid}")
    if kind == "number" and not any(b["kind"] == "calculation" for b in row["basis"]):
        problems.add(f"number-without-calculation:{cid}")
        return "needs-evidence"
    resolved: list[tuple[str, bytes]] = []  # (basis kind, what it says)
    figures: set[str] = set()
    for b in row["basis"]:
        ref = b["ref"]
        if b["kind"] == "file":
            body = sources.files.get(ref)
            if body is None:
                problems.add(f"basis-unresolved:{cid}:{ref}")
            elif hashlib.sha256(body).hexdigest() != b["sha256"]:
                problems.add(f"basis-hash-mismatch:{cid}:{ref}")
            else:
                resolved.append(("file", body))
        elif b["kind"] in ("command", "api-reference"):
            body = (sources.commands if b["kind"] == "command" else sources.references).get(ref)
            if body is None:
                problems.add(f"basis-unresolved:{cid}:{ref}")
            else:
                resolved.append((b["kind"], body))
        elif b["kind"] == "user-quote":
            if ref in sources.user_text:
                resolved.append(("user-quote", ref.encode("utf-8")))
            else:
                problems.add(f"basis-unresolved:{cid}:{ref}")
        elif b["kind"] == "calculation":
            repro = sources.calculations.get(ref)
            if repro is None or repro.status != "reproduced":
                problems.add(f"basis-unresolved:{cid}:{ref}")
            else:
                figures.update(value for _, value in repro.figures)
    if kind == "number":
        found = text in figures
    elif kind in NEEDS_REFERENCE:
        found = any(k == "api-reference" and contains(kind, text, body) for k, body in resolved)
        if not found and any(contains(kind, text, body) for _, body in resolved):
            problems.add(f"flag-without-apireference:{cid}")
            return "needs-evidence"
    else:
        found = any(contains(kind, text, body) for _, body in resolved)
    if found:
        return "grounded"
    if resolved or figures:
        problems.add(f"not-in-source:{cid}")
    return "needs-evidence"


def check_claims(claims: Sequence[Mapping[str, Any]], sources: Sources) -> Grounding:
    """Check the claims of a deliverable (rows of claim_id, text, kind, label, basis, eval_id) against the recorded `sources`. Never raises for a bad row."""
    if not isinstance(claims, (list, tuple)):
        raise ValueError("claims must be a list of rows")
    if not isinstance(sources, Sources):
        raise ValueError("sources must be a Sources")
    problems: set[str] = set()
    verdicts: dict[str, str] = {}
    violations: set[str] = set()
    for number, row in enumerate(claims, 1):
        if not _claim_ok(row):
            problems.add(f"claim-malformed:{number}")
            continue
        cid, label = row["claim_id"], row["label"]
        if cid in verdicts:
            problems.add(f"claim-duplicate:{cid}")
            verdicts[cid] = "needs-evidence"
            continue
        if label != "hypothesis" and row["eval_id"] is not None:
            problems.add(f"eval-on-non-hypothesis:{cid}")
        if label == "opinion":
            if row["kind"] != "statement":
                problems.add(f"opinion-not-statement:{cid}")
            verdicts[cid] = "opinion"
        elif label == "unknown":
            verdicts[cid] = "unknown"
        elif label == "hypothesis":
            if row["eval_id"] is None:
                problems.add(f"hypothesis-without-eval:{cid}")
            verdicts[cid] = "hypothesis"
        else:
            verdicts[cid] = _fact(row, sources, problems)
            if any(b["kind"] in GUESS_KINDS for b in row["basis"]):
                violations.add(cid)
    return Grounding(not problems, tuple(sorted(problems)), tuple(sorted(verdicts.items())), tuple(sorted(violations)))
