# SPDX-License-Identifier: AGPL-3.0-or-later
"""Computed figures: HIVESOS.md section 7.2, runtime eval RT-21. A figure counts only if executed code on a named source printed it.

`verify_calculation` is the `numerical-verifier`'s check of one Calculation record. For a `verified` record it never runs a script that is not the
one the record names: every input and the script are hashed against the record first, and a mismatch, a failed assertion, a disagreeing cross-check
or a nonzero recorded exit status rejects the record with no code run. Only then is the locked command run again through the caller's executor,
and the exit status and the output hash must reproduce. The figures are the `name=value` lines of that output, plain decimals or `unknown`.

`check_figures` then checks the figures of a deliverable against the reproductions: a figure with no calculation cannot pass as a fact, a figure
must be what the code printed (compared as exact decimals, so `3.3` and `3.30` agree and a float tail does not), and its label (`verified`, `sourced`
or `unknown`) must match what its calculation is. `check_correction` allows a corrected figure only from a new calculation that reproduces and
changes the value. `reconcile_figures` compares the analyst's figures with the verifier's own second method.

The schema keeps most Calculation fields as free text, so this module reads them by convention: the inputs, digests, script, command, assertions
and cross-check are JSON (see `tests/records.py::calculation_record`), the exit code is an integer in text, and the script prints `name=value` lines.

Known limits (shortcuts), each with its upgrade path:
- Only files under the workspace root are inputs. A URL input can be `sourced` only by a person; it cannot be hashed here. Upgrade: a fetcher with the
  API-reference rules (section 7.4).
- The interpreter path, interpreter version and library versions are recorded, not compared with the executor's. Upgrade: the qualification record
  names them and the executor reports them.
- A script must print the same bytes on every run, because the output hash is compared. A script with a timestamp or a random value never reproduces.
- Whether the arithmetic is right is shown by the cross-check and the second method, not judged here. Exact decimals, SciPy and the audit of the
  code before it runs stay the analyst's and the verifier's work.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

from hivesos import schema
from hivesos.evals import Executor, Run
from hivesos.evidence import _inspect
from hivesos.isolation import IsolationError, _check_name
from hivesos.store import ID_RE
from hivesos.workspace import SHA256

VALUE = r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|unknown"
FIGURE_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._:-]{0,127})=(" + VALUE + r")")
VALUE_RE = re.compile(VALUE)
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
EXIT = re.compile(r"-?[0-9]{1,9}")
LABELS = ("verified", "sourced", "unknown")
EXPECTED_LABEL = {"reproduced": "verified", "sourced": "sourced", "unknown": "unknown"}


@dataclass(frozen=True)
class Reproduction:
    status: str  # reproduced, sourced, unknown or rejected
    reasons: tuple[str, ...]  # sorted, once each; empty unless rejected
    figures: tuple[tuple[str, str], ...]  # (figure id, value text) printed by the replayed output, sorted
    output_sha256: str  # of the replayed output, empty when nothing ran

    def value(self, figure_id: str) -> str | None:
        return dict(self.figures).get(figure_id)


@dataclass(frozen=True)
class FigureCheck:
    ok: bool
    problems: tuple[str, ...]  # sorted, once each
    accepted: tuple[str, ...]  # ids of the figures with no problem, sorted


# ---- reading the record -------------------------------------------------------------------------


def _json(text: object) -> Any:
    try:
        return json.loads(text)  # the schema makes every field text
    except ValueError:
        return None


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _path(value: object) -> bool:
    try:
        _check_name(value)
    except IsolationError:
        return False
    return True


def _inputs(value: object) -> list[str] | None:
    return value if isinstance(value, list) and value and all(_path(p) for p in value) and len(set(value)) == len(value) else None


def _digests(value: object, inputs: list[str]) -> dict[str, dict[str, str]] | None:
    ok = (isinstance(value, dict) and set(value) == set(inputs)
          and all(isinstance(v, dict) and set(v) == {"sha256", "retrieved"} and isinstance(v["sha256"], str) and SHA256.fullmatch(v["sha256"])
                  and isinstance(v["retrieved"], str) and DATE.fullmatch(v["retrieved"]) for v in value.values()))
    return value if ok else None  # type: ignore[return-value]


def _script(value: object) -> dict[str, str] | None:
    ok = isinstance(value, dict) and set(value) == {"path", "sha256"} and _path(value["path"]) and isinstance(value["sha256"], str) and SHA256.fullmatch(value["sha256"])
    return value if ok else None  # type: ignore[return-value]


def _command(value: object) -> list[str] | None:
    return value if isinstance(value, list) and value and all(_text(a) for a in value) else None


def _assertions(value: object) -> list[dict[str, str]] | None:
    ok = isinstance(value, list) and value and all(isinstance(a, dict) and set(a) == {"assertion", "result"} and _text(a["assertion"]) and a["result"] in ("pass", "fail") for a in value)
    return value if ok else None  # type: ignore[return-value]


def _cross(value: object) -> dict[str, str] | None:
    ok = isinstance(value, dict) and set(value) == {"method", "result"} and _text(value["method"]) and value["result"] in ("agree", "disagree")
    return value if ok else None  # type: ignore[return-value]


def _rejected(*reasons: str, output: str = "") -> Reproduction:
    return Reproduction("rejected", tuple(sorted(set(reasons))), (), output)


def _file_reasons(root: Path, rel: str, expected: str, kind: str) -> str | None:
    """`input-missing:<path>` style reason for a file that is missing, unsafe or not the recorded bytes, else None. `kind` is `input` or `script`."""
    state, got = _inspect(root, rel)
    suffix = f":{rel}" if kind == "input" else ""
    if state != "ok":
        return f"{kind}-{state}{suffix}"
    return None if got == expected else f"{kind}-hash-mismatch{suffix}"


# ---- the verifier -------------------------------------------------------------------------------


def verify_calculation(record: object, root: str | Path, executor: Executor, *, verifier_invocation: str, verifier_model: str) -> Reproduction:
    """The numerical-verifier's check of one Calculation record against the workspace at `root`. Never raises for a bad record or a failing executor."""
    if not (_text(verifier_invocation) and _text(verifier_model)):
        raise ValueError("the verifier needs an invocation and a model identity")
    if schema.validate_record(record) or record["record_type"] != "calculation":  # type: ignore[index]
        return _rejected("invalid-record")
    assert isinstance(record, dict)
    if record["producer_invocation"] is None or record["actual_model"] is None:
        return _rejected("analyst-identity-unknown")
    if record["producer_invocation"] == verifier_invocation or record["actual_model"] == verifier_model:
        return _rejected("analyst-verifies-self")  # a separate invocation on a different model identity
    label = record["label"]
    if label == "unknown":
        return Reproduction("unknown", (), (), "") if record["limitations"].strip() else _rejected("unknown-without-reason")

    base = Path(root)
    inputs = _inputs(_json(record["input_sources_with_paths_or_urls"]))
    digests = _digests(_json(record["retrieval_dates_and_sha_256_digests"]), inputs) if inputs else None
    bad = ["input_sources_with_paths_or_urls"] if inputs is None else ["retrieval_dates_and_sha_256_digests"] if digests is None else []  # digests are judged against the inputs
    script = command = assertions = cross = None
    if label == "verified":
        script, command = _script(_json(record["script_path_and_sha_256"])), _command(_json(record["command"]))
        assertions, cross = _assertions(_json(record["assertions_run_and_results"])), _cross(_json(record["cross_check_method_and_result"]))
        bad += [name for name, value in (("script_path_and_sha_256", script), ("command", command), ("assertions_run_and_results", assertions),
                                         ("cross_check_method_and_result", cross)) if value is None]
        if not EXIT.fullmatch(record["exit_code"]):
            bad.append("exit_code")
    if bad:
        return _rejected(*(f"malformed:{field}" for field in bad))
    assert inputs and digests is not None

    reasons = [r for p in inputs if (r := _file_reasons(base, p, digests[p]["sha256"], "input"))]
    if label == "sourced":
        return Reproduction("sourced", (), (), "") if not reasons else _rejected(*reasons)

    assert script and command and assertions and cross
    if (r := _file_reasons(base, script["path"], script["sha256"], "script")):
        reasons.append(r)
    if script["path"] not in command:
        reasons.append("command-not-script")
    if int(record["exit_code"]) != 0:
        reasons.append("exit-nonzero")
    reasons += [f"assertion-failed:{n}" for n, a in enumerate(assertions, 1) if a["result"] != "pass"]
    if cross["result"] != "agree":
        reasons.append("cross-check-disagrees")
    if reasons:
        return _rejected(*reasons)  # no code runs when the record already fails

    try:
        run = executor(tuple(command), base)
    except Exception:
        return _rejected("executor-error")
    if not isinstance(run, Run) or not isinstance(run.output, bytes):
        return _rejected("executor-error")
    output = hashlib.sha256(run.output).hexdigest()
    if isinstance(run.exit_code, bool) or run.exit_code != int(record["exit_code"]):
        reasons.append("rerun-exit-mismatch")
    if output != record["raw_output_hash"]:
        reasons.append("output-mismatch")
    figures: dict[str, str] = {}
    for line in run.output.decode("utf-8", errors="replace").splitlines():
        found = FIGURE_LINE.fullmatch(line)
        if found:
            if figures.setdefault(found.group(1), found.group(2)) != found.group(2):
                reasons.append(f"figure-duplicate:{found.group(1)}")
    if not figures:
        reasons.append("no-figures")
    if reasons:
        return _rejected(*reasons, output=output)
    return Reproduction("reproduced", (), tuple(sorted(figures.items())), output)


# ---- the figures of a deliverable ---------------------------------------------------------------


def _same(a: str, b: str) -> bool:
    return a == b if "unknown" in (a, b) else Decimal(a) == Decimal(b)


def _row_ok(row: object) -> bool:
    return (isinstance(row, dict) and set(row) == {"figure_id", "value", "calculation_id", "label"} and isinstance(row["figure_id"], str) and ID_RE.fullmatch(row["figure_id"]) is not None
            and isinstance(row["value"], str) and VALUE_RE.fullmatch(row["value"]) is not None and row["label"] in LABELS
            and (row["calculation_id"] is None or (isinstance(row["calculation_id"], str) and ID_RE.fullmatch(row["calculation_id"]) is not None)))


def _problem(row: Mapping[str, Any], reproductions: Mapping[str, Reproduction]) -> str | None:
    figure_id, value, label, calc = row["figure_id"], row["value"], row["label"], row["calculation_id"]
    if calc is None:
        if label != "unknown":
            return f"figure-without-calculation:{figure_id}"
        return None if value == "unknown" else f"unknown-with-value:{figure_id}"
    repro = reproductions.get(calc)
    if repro is None or repro.status == "rejected":
        return f"calculation-unverified:{figure_id}"
    printed = repro.value(figure_id)
    if repro.status == "reproduced" and label == "unknown" and printed == "unknown" and value == "unknown":
        return None  # the code itself printed unknown
    if label != EXPECTED_LABEL[repro.status]:
        return f"label-mismatch:{figure_id}"
    if repro.status == "unknown":
        return None if value == "unknown" else f"unknown-with-value:{figure_id}"
    if repro.status == "reproduced" and (printed is None or printed == "unknown" or not _same(value, printed)):
        return f"figure-mismatch:{figure_id}"
    return None


def check_figures(figures: Sequence[Mapping[str, Any]], reproductions: Mapping[str, Reproduction]) -> FigureCheck:
    """Check the figures of a deliverable (rows of figure_id, value, calculation_id or None, label) against the reproductions by calculation id."""
    if not isinstance(figures, (list, tuple)):
        raise ValueError("figures must be a list of rows")
    if not (isinstance(reproductions, Mapping) and all(isinstance(v, Reproduction) for v in reproductions.values())):
        raise ValueError("reproductions maps calculation ids to Reproduction values")
    problems: set[str] = set()
    seen: dict[str, int] = {}
    good: list[Mapping[str, Any]] = []
    for number, row in enumerate(figures, 1):
        if not _row_ok(row):
            problems.add(f"figure-malformed:{number}")
            continue
        seen[row["figure_id"]] = seen.get(row["figure_id"], 0) + 1
        if seen[row["figure_id"]] == 2:
            problems.add(f"figure-duplicate:{row['figure_id']}")
        good.append(row)
    flagged = {p.split(":", 1)[1] for p in problems if p.startswith("figure-duplicate:")}
    accepted = []
    for row in good:
        problem = _problem(row, reproductions)
        if problem:
            problems.add(problem)
        elif row["figure_id"] not in flagged:
            accepted.append(row["figure_id"])
    return FigureCheck(not problems, tuple(sorted(problems)), tuple(sorted(accepted)))


def check_correction(old: Mapping[str, Any], new: Mapping[str, Any], reproductions: Mapping[str, Reproduction], *, reason: str) -> list[str]:
    """[] when `new` corrects `old` as section 7.2 item 7 asks: the same figure, a new calculation that reproduces, a changed value and a stated reason."""
    if not isinstance(reason, str):
        raise ValueError("the reason is text")
    if not (_row_ok(old) and _row_ok(new)):
        return ["correction-malformed"]
    problems = set(check_figures([new], reproductions).problems)
    if old["figure_id"] != new["figure_id"]:
        problems.add("correction-changes-figure")
    if old["calculation_id"] == new["calculation_id"]:
        problems.add("correction-reuses-calculation")
    if not reason.strip():
        problems.add("correction-without-reason")
    if _same(old["value"], new["value"]):
        problems.add("correction-unchanged")
    return sorted(problems)


def reconcile_figures(analyst: Reproduction, verifier: Reproduction) -> list[str]:
    """[] when two reproduced calculations give the same figures as exact decimals, else every difference, sorted."""
    if analyst.status != "reproduced" or verifier.status != "reproduced":
        return ["not-reproduced"]
    a, b = dict(analyst.figures), dict(verifier.figures)
    return sorted([f"figure-only-in-analyst:{k}" for k in a.keys() - b.keys()] + [f"figure-only-in-verifier:{k}" for k in b.keys() - a.keys()]
                  + [f"figure-disagrees:{k}" for k in a.keys() & b.keys() if not _same(a[k], b[k])])
