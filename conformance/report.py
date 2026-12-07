# SPDX-License-Identifier: AGPL-3.0-or-later
"""The JSON conformance report (release plan item C3): every eval run, its result, the host, and the source tree it ran on, in one sealed record.

The tree is bound by one SHA-256 over every file's name and content hash (hivesos.workspace.Snapshot framing), taken before and after the run. A tree
that changed during the run, or could not be read after it, is a report problem. `report_sha256` is the canonical hash (hivesos.evidence.canonical) of
every other field. It is not a signature: anyone can reseal a report, so `verify` also rechecks every invariant a resealer would have to keep consistent.
A report is `FAKE_PASS` on fakes, never `LIVE_PASS`.

The report and the console carry no value a fixture produced at run time: checks and planted faults are numbered, and each problem is one fixed code
(owner decision, 2026-12-06). A run-time value can hold a path that names the account or a credential, and no scrub can be complete. Rerun an eval
locally to see the values.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from conformance import EVAL_IDS
from conformance.runner import Fixture, Result
from conformance.support import ROOT, sha
from hivesos.evidence import canonical, digest
from hivesos.inventory import _host
from hivesos.isolation import _walk
from hivesos.workspace import Snapshot

FORMAT = "hivesos-conformance-report"
VERSION = 1
STATUSES = ("FAKE_PASS", "FAIL", "NOT_RUN")
# shortcut: mirrors .gitignore by hand, upgrade: read the ignore rules from git if the two drift
SKIP_TOP = (".git", ".venv", ".hivesos-private", "sessions", "generated")
SKIP_ANY = ("__pycache__", ".DS_Store")
OUTPUT_DIR = "generated"  # the one place inside the repository a report may be written: ignored by git and by `tree`
CONTROL_PROBLEMS = ("control-not-detected", "control-crashed", "control-timed-out")
PLAIN_PROBLEMS = ("no-checks", "no-negative-control")


def _files(root: str | os.PathLike[str]) -> dict[str, str]:
    """Relative name to SHA-256 for every file under root. A symlink, special or unreadable entry raises ValueError, because its content cannot be bound."""
    files: dict[str, str] = {}
    unsafe: list[str] = []
    for name, kind, real in _walk(Path(root), skip=SKIP_TOP):
        if name.endswith(".pyc") or any(p in SKIP_ANY for p in name.split("/")):
            continue
        try:
            if kind != "file":
                raise OSError(kind)
            with open(real, "rb") as handle:
                files[name] = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError:
            unsafe.append(name)
    if unsafe:
        raise ValueError("cannot bind: " + ", ".join(sorted(unsafe)))
    return files


def _snapshot(files: Mapping[str, str]) -> dict[str, Any]:
    return {"sha256": Snapshot(files).digest, "files": len(files)}


def tree(root: str | os.PathLike[str]) -> dict[str, Any]:
    """The digest and file count of the tree under root."""
    return _snapshot(_files(root))


def allowed_output(path: Path, root: Path = ROOT) -> bool:
    """A report path is allowed outside root, or under root's ignored output directory. root is found by file identity, not by spelling, so a
    differently cased or linked path to the same directory is still inside it."""
    home = os.stat(root)
    below: list[str] = []  # names from the leaf up to the child of root
    for here in (path, *path.parents):
        try:
            if os.path.samestat(os.stat(here), home):
                return len(below) > 1 and below[-1] == OUTPUT_DIR
        except OSError:  # a part that does not exist yet is not root
            pass
        below.append(here.name)
    return True


def output_path(value: str, root: Path = ROOT) -> Path | None:
    """The report path for a typed value, or None when it is refused: a link, an existing directory, or a place that could replace a source file.
    The parent is resolved and the leaf is not, so a link at the leaf is refused instead of followed."""
    typed = Path(value)
    path = typed.parent.resolve() / typed.name  # "", "." and ".." name a directory, refused below
    if path.is_symlink() or path.is_dir() or not allowed_output(path, root):
        return None
    return path


def _code(problem: str, controls: Mapping[str, str]) -> str:
    kind, _, detail = problem.partition(": ")
    if kind == "real":
        return "real: scenario-error" if detail.startswith("error: ") else "real: timeout" if detail.startswith("timeout: ") else "real: check-failed"
    if kind in CONTROL_PROBLEMS and detail in controls:
        return f"{kind}: {controls[detail]}"
    return kind if kind in PLAIN_PROBLEMS and not detail else "unknown-problem"


def entry(fixture: Fixture, result: Result) -> dict[str, Any]:
    """The public row for one eval: numbered checks and planted faults, fixed problem codes, and the fixture's source file by path and hash."""
    controls = {name: f"control-{n}" for n, name in enumerate(sorted(fixture.sabotage), 1)}  # the order execute() tries them in
    source = Path(inspect.getsourcefile(fixture.scenario) or "").resolve()
    return {"eval_id": result.eval_id, "title": fixture.title, "status": result.status, "checks": result.checks,
            "check_names": [f"check-{n}" for n in range(1, result.checks + 1)], "controls": [controls[name] for name in result.controls],
            "problems": [_code(p, controls) for p in result.problems],
            "source": {"path": source.relative_to(ROOT).as_posix(), "sha256": sha(source.read_bytes())}}


def not_run(eval_id: str) -> dict[str, Any]:
    return {"eval_id": eval_id, "status": "NOT_RUN", "problems": ["no-fixture"]}


def tally(evals: Sequence[Any]) -> dict[str, int]:
    return {status: sum(1 for e in evals if e["status"] == status) for status in STATUSES}


def exit_status(counts: Mapping[str, int], arguments: Sequence[str], problems: Sequence[str]) -> int:
    """The command's exit status: 1 on any FAIL, on any NOT_RUN with --require-all, or on a report problem."""
    return 1 if counts["FAIL"] or ("--require-all" in arguments and counts["NOT_RUN"]) or problems else 0


def selection(arguments: Sequence[str]) -> list[str]:
    """The eval ids a command line runs, in order."""
    wanted = [a for a in arguments if a != "--require-all"]
    return list(EVAL_IDS) if "--require-all" in arguments or not wanted else wanted


def seal(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "report_sha256": digest(body)}


def build(evals: Sequence[dict[str, Any]], *, snapshot: dict[str, Any], after: dict[str, Any] | None, arguments: Sequence[str],
          when: str | None = None) -> dict[str, Any]:
    """`after` is None when the tree could not be read after the run, which is not the tree it ran on."""
    when = when or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    counts = tally(evals)
    problems = [] if after == snapshot else ["snapshot-changed-during-run"]
    return seal({"format": FORMAT, "version": VERSION, "live": False, "generated_at": when, "arguments": list(arguments), "host": _host(),
                 "snapshot": snapshot, "evals": list(evals), "counts": counts, "problems": problems,
                 "exit": exit_status(counts, arguments, problems)})


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(s, str) for s in value)


def _row_holds(row: Mapping[str, Any], files: Mapping[str, str]) -> bool:
    """A row is a bare no-fixture row, or a fixture row whose source is in the tree with the same hash and whose result is consistent."""
    if "source" not in row:
        return row == not_run(row["eval_id"])
    src, checks, names, controls, problems = (row.get(k) for k in ("source", "checks", "check_names", "controls", "problems"))
    if not (isinstance(src, dict) and isinstance(src.get("path"), str) and files.get(src["path"]) == src.get("sha256")
            and type(checks) is int and checks >= 0 and names == [f"check-{n}" for n in range(1, checks + 1)] and _strings(controls) and _strings(problems)):
        return False
    return checks > 0 and bool(controls) and not problems if row["status"] == "FAKE_PASS" else bool(problems)


def verify(report: object, root: str | os.PathLike[str]) -> list[str]:
    """[] only when the report is intact and fake-only, recorded no problem, covers exactly the evals its arguments select, every row is consistent and
    bound to a source file in the tree, its counts and exit status follow, and the tree under root is the one it ran on. Otherwise the problems,
    the recorded ones first."""
    if not isinstance(report, dict) or report.get("format") != FORMAT:
        return ["not-a-report"]
    body = {k: v for k, v in report.items() if k != "report_sha256"}
    try:
        if digest(body) != report.get("report_sha256"):
            return ["report-hash-mismatch"]
        version, evals, counts, recorded, arguments, code = (report[k] for k in ("version", "evals", "counts", "problems", "arguments", "exit"))
        snapshot = report["snapshot"]
        if not (type(version) is int and _strings(recorded) and _strings(arguments) and isinstance(evals, list) and all(isinstance(e, dict) for e in evals)
                and isinstance(counts, dict) and set(counts) == set(STATUSES) and all(type(n) is int for n in counts.values()) and type(code) is int):
            return ["malformed"]
        if version != VERSION:
            return ["unsupported-version"]
        if report["live"] is not False or any(e["status"] not in STATUSES for e in evals):
            return ["not-a-fake-report"]
        problems = list(recorded)
        if any(a not in (*EVAL_IDS, "--require-all") for a in arguments) or [e["eval_id"] for e in evals] != selection(arguments):
            problems.append("eval-coverage-mismatch")
        if tally(evals) != counts:
            problems.append("counts-mismatch")
        if code != exit_status(counts, arguments, recorded):
            problems.append("exit-mismatch")
    except (KeyError, TypeError, ValueError):
        return ["malformed"]
    try:
        files = _files(root)
    except ValueError:
        return problems + ["snapshot-unbindable"]
    if _snapshot(files) != snapshot:
        problems.append("snapshot-mismatch")
    try:
        if not all(_row_holds(row, files) for row in evals):
            problems.append("fixture-evidence-mismatch")
    except (KeyError, TypeError):
        problems.append("fixture-evidence-mismatch")
    return problems


def write(report: dict[str, Any], path: str | os.PathLike[str]) -> None:
    """Write LF JSON through a fresh temporary sibling, so a failed write never leaves half a report and no existing file is followed or replaced
    except the target itself."""
    data = (json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    canonical(report)  # refuses a value with no single JSON form before anything is written
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
