# SPDX-License-Identifier: AGPL-3.0-or-later
"""The JSON conformance report (release plan item C3): every eval run, its result, the host, and the source tree it ran on, in one sealed record.

The tree is bound by one SHA-256 over every file's name and content hash (hivesos.workspace.Snapshot framing), taken before and after the run. A tree
that changed during the run, or could not be read after it, is a report problem. `report_sha256` is the canonical hash (hivesos.evidence.canonical) of
every other field. It is not a signature: anyone can reseal a report, so `verify` also rechecks every invariant a resealer would have to keep consistent.
A report is `FAKE_PASS` on fakes, never `LIVE_PASS`.

The report and the console carry no value a fixture produced at run time: checks and planted faults are numbered, and each problem is one fixed code
(owner decision, 2026-12-06). A run-time value can hold a path that names the account or a credential, and no scrub can be complete. Rerun an eval
locally to see the values.

`python3 -m conformance.report PATH` checks a report file against the checkout it runs from and prints `consistent` or the problem codes. That cannot
show a run happened. The release check is `--expected-sha256 DIGEST PATH`, with the digest taken from the record of whoever ran the evals. Like the
release run it is refused unless Python was started with -B -E -S, with no pycache prefix, on a tree with no compiled file.
"""
from __future__ import annotations

import builtins
import contextlib
import hashlib
import inspect
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence, TextIO

from conformance import EVAL_IDS, fixtures
from conformance.runner import Fixture, Result
from conformance.support import ROOT, sha
from hivesos.evidence import digest
from hivesos.inventory import _host
from hivesos.isolation import _walk
from hivesos.workspace import Snapshot

FORMAT = "hivesos-conformance-report"
VERSION = 1
STATUSES = ("FAKE_PASS", "FAIL", "NOT_RUN")
# shortcut: mirrors .gitignore by hand, upgrade: read the ignore rules from git if the two drift
SKIP_TOP = (".git", ".venv", ".hivesos-private", "sessions", "generated")
SKIP_ANY = ("__pycache__", ".DS_Store")
CONTROL_PROBLEMS = ("control-not-detected", "control-crashed", "control-timed-out")
PLAIN_PROBLEMS = ("no-checks", "no-negative-control")
ROW_CODES = ("real: check-failed", "real: scenario-error", "real: timeout", "unknown-problem", *PLAIN_PROBLEMS)
REPORT_PROBLEMS = ("snapshot-changed-during-run",)
REPORT_KEYS = {"format", "version", "live", "generated_at", "arguments", "host", "snapshot", "evals", "counts", "problems", "exit", "report_sha256"}
ROW_KEYS = {"eval_id", "title", "status", "checks", "check_names", "controls", "problems", "source"}
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
HOST_FIELDS = {  # all a report may say about the host: no free text from the machine or from a resealer
    "system": re.compile(r"Darwin|Linux|Windows|unknown"),
    "release": re.compile(r"[0-9]{1,6}(\.[0-9]{1,6}){0,3}|unknown"),
    "machine": re.compile(r"x86_64|AMD64|arm64|ARM64|aarch64|armv7l|i[3-6]86|ppc64le|s390x|riscv64|unknown"),
    "python": re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}"),
}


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


def bytecode(root: str | os.PathLike[str]) -> bool:
    """True when the tree holds a compiled file, or a __pycache__ entry Python could read one through, a link included. The tree hash skips them, so a
    release step must start with none, or it may run code no hash covers."""
    return any(name.endswith(".pyc") or "__pycache__" in name.split("/") for name, _, _ in _walk(Path(root), skip=SKIP_TOP))


def release_refusal(root: str | os.PathLike[str]) -> str | None:
    """Why this interpreter must not run a release step on root, or None. -X pycache_prefix reads bytecode from outside the tree."""
    if not (sys.flags.dont_write_bytecode and sys.flags.ignore_environment and sys.flags.no_site) or sys.pycache_prefix is not None:
        return "release-run-needs-B-E-S"
    return "bytecode-cache-present" if bytecode(root) else None


def _code(problem: str, controls: Mapping[str, str]) -> str:
    kind, _, detail = problem.partition(": ")
    if kind == "real":
        return "real: scenario-error" if detail.startswith("error: ") else "real: timeout" if detail.startswith("timeout: ") else "real: check-failed"
    if kind in CONTROL_PROBLEMS and detail in controls:
        return f"{kind}: {controls[detail]}"
    return kind if kind in PLAIN_PROBLEMS and not detail else "unknown-problem"


def _source(fixture: Fixture) -> Path:
    return Path(inspect.getsourcefile(fixture.scenario) or "").resolve()


def _controls(fixture: Fixture) -> dict[str, str]:
    return {name: f"control-{n}" for n, name in enumerate(sorted(fixture.sabotage), 1)}  # the order execute() tries them in


def entry(fixture: Fixture, result: Result) -> dict[str, Any]:
    """The public row for one eval: numbered checks and planted faults, fixed problem codes, and the fixture's source file by path and hash."""
    controls = _controls(fixture)
    source = _source(fixture)
    return {"eval_id": result.eval_id, "title": fixture.title, "status": result.status, "checks": result.checks,
            "check_names": [f"check-{n}" for n in range(1, result.checks + 1)], "controls": [controls[name] for name in result.controls],
            "problems": [_code(p, controls) for p in result.problems],
            "source": {"path": source.relative_to(ROOT).as_posix(), "sha256": sha(source.read_bytes())}}


def _plain_host() -> dict[str, str]:
    """The host reduced to what HOST_FIELDS allows. A kernel release suffix is free text, so only its leading numbers are kept."""
    host = _host()
    host["release"] = host["release"].partition("-")[0]
    return {key: value if HOST_FIELDS[key].fullmatch(value) else "unknown" for key, value in host.items()}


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
    return seal({"format": FORMAT, "version": VERSION, "live": False, "generated_at": when, "arguments": list(arguments), "host": _plain_host(),
                 "snapshot": snapshot, "evals": list(evals), "counts": counts, "problems": problems,
                 "exit": exit_status(counts, arguments, problems)})


def _strings(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(s, str) for s in value)


def _row_holds(row: Mapping[str, Any], files: Mapping[str, str], fixture: Fixture | None) -> bool:
    """A row is a bare no-fixture row for an eval with no registered fixture, or exactly the row entry() can give for the registered fixture: its
    title, its source file by path with the tree's hash, numbered checks and planted faults, and fixed problem codes consistent with its status.
    The registry is the checkout's own, never the report's claim."""
    if fixture is None or "source" not in row:
        return fixture is None and row == not_run(row["eval_id"])
    path = _source(fixture).relative_to(ROOT).as_posix()
    if set(row) != ROW_KEYS or row["title"] != fixture.title or path not in files or row["source"] != {"path": path, "sha256": files[path]}:
        return False
    checks, names, controls, problems = (row[k] for k in ("checks", "check_names", "controls", "problems"))
    if not (type(checks) is int and _strings(names) and checks == len(names) and all(name == f"check-{n}" for n, name in enumerate(names, 1))
            and _strings(controls) and _strings(problems)):
        return False
    labels = list(_controls(fixture).values())
    if controls != [label for label in labels if label in controls]:  # caught faults, in order
        return False
    if "real: timeout" in problems:  # the run stopped there: no check is counted and no planted fault was tried
        done = problems[:-1]
        return (checks == 0 and not controls and set(done) <= {"real: check-failed", "real: scenario-error"}  # the timeout is last
                and row["status"] == ("FAIL" if done else "NOT_RUN"))
    tried = [p.partition(": ")[2] for p in problems if p.partition(": ")[0] in CONTROL_PROBLEMS]
    late = sum(p.startswith("control-timed-out: ") for p in problems)
    return (set(problems) <= {*ROW_CODES, *(f"{kind}: {label}" for kind in CONTROL_PROBLEMS for label in labels)}
            and sorted([*controls, *tried]) == sorted(labels)  # each planted fault once: caught, or exactly one problem
            and ("no-checks" in problems) == (checks == 0) and ("no-negative-control" in problems) == (not labels)
            and row["status"] == ("FAIL" if len(problems) > late else "NOT_RUN" if late else "FAKE_PASS"))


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
        snapshot, host = report["snapshot"], report["host"]
        if not (set(report) == REPORT_KEYS and STAMP.fullmatch(report["generated_at"])
                and isinstance(host, dict) and set(host) == set(HOST_FIELDS)
                and all(HOST_FIELDS[k].fullmatch(v) for k, v in host.items())
                and isinstance(snapshot, dict) and type(snapshot.get("files")) is int and type(version) is int and _strings(recorded)
                and set(recorded) <= set(REPORT_PROBLEMS) and _strings(arguments) and isinstance(evals, list) and all(isinstance(e, dict) for e in evals)
                and isinstance(counts, dict) and set(counts) == set(STATUSES) and all(type(n) is int for n in counts.values()) and type(code) is int):
            return ["malformed"]
        datetime.strptime(report["generated_at"], "%Y-%m-%dT%H:%M:%SZ")  # the pattern alone allows a date that never was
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
        bound = _snapshot(files)  # a name with no UTF-8 form cannot be framed either
    except ValueError:
        return problems + ["snapshot-unbindable"]
    if bound != snapshot:
        problems.append("snapshot-mismatch")
    try:
        known = fixtures()
        if not all(_row_holds(row, files, known.get(row["eval_id"])) for row in evals):
            problems.append("fixture-evidence-mismatch")
    except (KeyError, TypeError, ValueError):
        problems.append("fixture-evidence-mismatch")
    return problems


def render(report: dict[str, Any]) -> str:
    """The report as the command prints it: ASCII JSON with LF lines, so no console or locale encoding changes the bytes a release record pins."""
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def _load(data: bytes) -> object:
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)


def verify_release(data: bytes, root: str | os.PathLike[str], expected: str) -> list[str]:
    """[] only when data is the exact file whose SHA-256 the release record holds, it verifies, and every eval of a --require-all run is a FAKE_PASS.
    The digest must come from that record: the hash inside a report says nothing about who made it."""
    if hashlib.sha256(data).hexdigest() != expected.lower():
        return ["release-evidence-mismatch"]
    report = _load(data)
    problems = verify(report, root)
    if not problems and ("--require-all" not in report["arguments"] or report["counts"]["FAKE_PASS"] != len(EVAL_IDS)):
        return ["release-evals-incomplete"]  # an exit status of 0 follows from the verified counts
    return problems


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """The parser keeps the last of a repeated key, so an earlier value would pass every check unseen."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a repeated key")
    return found


def error_kind(err: BaseException) -> str:
    """The nearest built-in class of an error. A class made at run time can be named anything, a path or a credential included, and its metaclass can
    override the usual reads, so both go through type's own descriptors."""
    name_of, bases_of = type.__dict__["__name__"].__get__, type.__dict__["__mro__"].__get__
    return next(name_of(c) for c in bases_of(type(err)) if getattr(builtins, name_of(c), None) is c)


@contextlib.contextmanager
def quiet() -> Iterator[tuple[TextIO, TextIO]]:
    """Streams for a command's own lines, on duplicates of descriptors 1 and 2, which then point at the null device until the process ends. So nothing the
    checkout's code prints reaches the console: not from a thread or child past its time limit, nor a warning that names an absolute path."""
    with open(os.devnull, "wb") as discard, os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n") as console, \
            os.fdopen(os.dup(2), "w", encoding="utf-8", newline="\n") as errors:
        os.dup2(discard.fileno(), 1)
        os.dup2(discard.fileno(), 2)
        yield console, errors


def guarded(command: Callable[[], int], errors: TextIO | None = None) -> int:
    """Run a command's entry point. A traceback names absolute paths, which may name the account, so only the error's kind is printed."""
    try:
        return command()
    except Exception as err:
        print(f"internal-error: {error_kind(err)}", file=errors or sys.stderr)
        return 2


def main(argv: Sequence[str], root: str | os.PathLike[str] = ROOT, console: TextIO | None = None, errors: TextIO | None = None) -> int:
    """Check the report file against root. Prints each problem code, or "consistent", or "verified" for the pinned release check; exit 0 for those,
    1 for problems, 2 for a file that cannot be read."""
    console, errors = console or sys.stdout, errors or sys.stderr
    pinned = len(argv) == 3 and argv[0] == "--expected-sha256"
    if len(argv) != 1 and not pinned:
        print("usage: python3 -m conformance.report [--expected-sha256 DIGEST] PATH", file=errors)
        return 2
    try:
        data = Path(argv[-1]).read_bytes()
        problems = verify_release(data, root, argv[1]) if pinned else verify(_load(data), root)
    except (OSError, ValueError, RecursionError) as err:  # named by kind only: its message carries the path
        print(f"cannot read the report: {error_kind(err)}", file=errors)
        return 2
    print("\n".join(problems) or ("verified" if pinned else "consistent"), file=console)
    return 1 if problems else 0


def cli() -> int:
    """The command as run. The pinned check is a release step, so it needs the same interpreter and clean tree as the release run."""
    def command() -> int:
        refusal = release_refusal(ROOT) if sys.argv[1:2] == ["--expected-sha256"] else None
        if refusal:
            print(refusal, file=errors)
            return 2
        return main(sys.argv[1:], console=console, errors=errors)

    with quiet() as (console, errors):
        return guarded(command, errors)


if __name__ == "__main__":
    sys.exit(cli())
