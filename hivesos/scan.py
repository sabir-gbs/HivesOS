# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scan before change: HIVESOS.md section 7.6, runtime eval RT-25. The verifier compares a worker's scan record with the base tree and the change.

A worker records what it read and searched, the reach list of every path the change must touch, and the minimal change, before its first edit.
`verify` then decides, by code, one of four things for a change:

- `rejected`: there is no scan record at all.
- `invalid`: the record is malformed, or it does not reproduce on the base tree (another base snapshot or work package, a file hash that is not the
  base's, a search whose count or result hash differs when rerun). A change made under an invalid record cannot be accepted.
- `needs-evidence`: the record is sound but the change does not match it: a changed path outside the reach list (`outside`), a reach-list path left
  unchanged with no recorded reason (`unchanged-unexplained`), or a changed file that exists at the base and was never read (`unread`). The worker
  amends the record with a reason, or reverts the change, and the change is verified again.
- `accepted`: none of that applies. The comparison result is recorded as `within`.

`amend` appends a reach or unchanged amendment and keeps the old ones. A verdict names the SHA-256 of the exact record it judged, so an amendment made
after a verdict no longer matches it (`verdict_matches`): a reach list can be amended only before the verification that accepts it.

Known limits (shortcuts), each with its upgrade path:
- The comparison is by path. An unrequested extra feature inside a file that is on the reach list is not seen here; the auditors read the diff.
  Upgrade: record the changed functions in the reach list and compare at that level.
- A search is a case-sensitive regular expression over the lines of the text files whose names match a glob. The verifier checks that it
  reproduces, not that it was the right search. A binary file (one with a NUL byte) is skipped.
- The base tree is held in memory as bytes. Upgrade: read the files on demand from a materialized base.
- Path names compare exactly, so a path spelled in another case is outside the reach list. This refuses more, never less.
"""
from __future__ import annotations

import copy
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping

from hivesos.evidence import digest
from hivesos.security import MAX_PATTERN, glob_match
from hivesos.store import ID_RE
from hivesos.workspace import SHA256, SKIP, Patch, Snapshot, WorkspaceError, _name

KEYS = {"scan_id", "work_package_id", "base_snapshot", "files_read", "searches", "reach_list", "minimal_change", "amendments"}
KINDS = ("reach", "unchanged")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


@dataclass(frozen=True)
class Verdict:
    status: str  # accepted, needs-evidence, invalid or rejected
    reasons: tuple[str, ...]  # sorted, once each
    comparison: str | None  # within, outside or unchanged-unexplained once the record has reproduced, else None
    record_sha256: str | None  # the hash of the exact record judged, None when there was none or it was malformed


def verdict_matches(verdict: object, scan: object) -> bool:
    """Whether `verdict` was reached on exactly this record. An amendment made afterwards makes it false."""
    if not isinstance(verdict, Verdict):
        return False
    try:
        return digest(scan) == verdict.record_sha256
    except ValueError:
        return False


# ---- searches -----------------------------------------------------------------------------------


def run_search(files: Mapping[str, bytes], pattern: str, scope: str) -> tuple[int, str]:
    """Run a search on a tree of name -> bytes. A hit is `name:line` for every line matching `pattern` in the text files whose name matches the
    glob `scope`. Returns the number of hits and the SHA-256 of the hits joined by newlines, in name and line order."""
    if not (isinstance(pattern, str) and 0 < len(pattern) <= MAX_PATTERN and isinstance(scope, str) and scope):
        raise ValueError("a search needs a pattern of 1 to %d characters and a scope" % MAX_PATTERN)
    try:
        regex = re.compile(pattern)
    except re.error:
        raise ValueError("the search pattern is not a regular expression") from None
    hits = []
    for name in sorted(files):
        if not glob_match(scope, name) or b"\0" in files[name]:
            continue
        for number, line in enumerate(files[name].decode("utf-8", errors="replace").splitlines(), 1):
            if regex.search(line):
                hits.append(f"{name}:{number}")
    return len(hits), hashlib.sha256("\n".join(hits).encode("utf-8")).hexdigest()


# ---- the record ---------------------------------------------------------------------------------


def _path(value: object) -> bool:
    try:
        _name(value, SKIP)
    except WorkspaceError:
        return False
    return True


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _sha(value: object) -> bool:
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def _rows(value: object, keys: set[str]) -> bool:
    return isinstance(value, list) and all(isinstance(r, dict) and set(r) == keys for r in value)


def _unique(rows: list[dict[str, Any]]) -> bool:
    return len({r["path"].casefold() for r in rows}) == len(rows)  # two spellings of one name are ambiguous on another platform


def _amendments_ok(scan: Mapping[str, Any]) -> bool:
    rows = scan["amendments"]
    if not _rows(rows, {"path", "kind", "reason", "timestamp"}):
        return False
    reach = {r["path"] for r in scan["reach_list"]}  # the caller has checked the reach list
    for a in rows:
        if not (_path(a["path"]) and a["kind"] in KINDS and _text(a["reason"]) and isinstance(a["timestamp"], str) and TIMESTAMP.fullmatch(a["timestamp"])):
            return False
        if (a["kind"] == "unchanged") != (a["path"] in reach):
            return False  # an unchanged reason names a reach-list path, and a reach amendment names a new one
        reach.add(a["path"])
    return True


def _malformed(scan: object) -> list[str]:
    if not isinstance(scan, dict):
        return ["malformed:record"]
    if set(scan) != KEYS:
        return ["malformed:keys"]
    bad = []
    if not (isinstance(scan["scan_id"], str) and ID_RE.fullmatch(scan["scan_id"])):
        bad.append("scan_id")
    if not (isinstance(scan["work_package_id"], str) and ID_RE.fullmatch(scan["work_package_id"])):
        bad.append("work_package_id")
    if not _sha(scan["base_snapshot"]):
        bad.append("base_snapshot")
    read, found, reach = scan["files_read"], scan["searches"], scan["reach_list"]
    if not (_rows(read, {"path", "sha256"}) and all(_path(r["path"]) and _sha(r["sha256"]) for r in read) and _unique(read)):
        bad.append("files_read")
    if not (_rows(found, {"pattern", "scope", "count", "result_sha256"})
            and all(_text(r["pattern"]) and _text(r["scope"]) and isinstance(r["count"], int) and not isinstance(r["count"], bool) and r["count"] >= 0 and _sha(r["result_sha256"]) for r in found)):
        bad.append("searches")
    reach_ok = _rows(reach, {"path", "reason"}) and bool(reach) and all(_path(r["path"]) and _text(r["reason"]) for r in reach) and _unique(reach)
    if not reach_ok:
        bad.append("reach_list")
    if not _text(scan["minimal_change"]):
        bad.append("minimal_change")
    if reach_ok and not _amendments_ok(scan):  # amendments are judged against a sound reach list
        bad.append("amendments")
    return [f"malformed:{name}" for name in bad]


def amend(scan: Mapping[str, Any], *, path: str, kind: str, reason: str, timestamp: str) -> dict[str, Any]:
    """A copy of `scan` with one amendment appended and the earlier ones kept. `kind` is `reach` (add a path to the reach list, with the reason it must
    be reached) or `unchanged` (give the reason a reach-list path stays unchanged). Raises ValueError if the result is not a well-formed record."""
    if not isinstance(scan, dict):
        raise ValueError("a scan record is a mapping")
    out = copy.deepcopy(scan)
    if not isinstance(out.get("amendments"), list):
        raise ValueError("a scan record has a list of amendments")
    out["amendments"].append({"path": path, "kind": kind, "reason": reason, "timestamp": timestamp})
    problems = _malformed(out)
    if problems:
        raise ValueError("the amended record is not valid: " + ", ".join(problems))
    return out


# ---- the verifier -------------------------------------------------------------------------------


def verify(scan: object, files: Mapping[str, bytes], patch: Patch, *, work_package: str) -> Verdict:
    """Judge the change `patch` made on the base tree `files` (name -> bytes) for `work_package` against its scan record. Never raises for a bad record."""
    if not (isinstance(files, Mapping) and all(isinstance(k, str) and type(v) is bytes for k, v in files.items())):
        raise ValueError("files maps names to bytes")
    if not isinstance(patch, Patch):
        raise ValueError("patch must be a Patch")
    if not (isinstance(work_package, str) and ID_RE.fullmatch(work_package)):
        raise ValueError("work_package must be an id")
    if scan is None:
        return Verdict("rejected", ("scan-missing",), None, None)
    problems = _malformed(scan)
    if problems:
        return Verdict("invalid", tuple(problems), None, None)
    assert isinstance(scan, dict)
    record_sha = digest(scan)
    base = Snapshot({name: hashlib.sha256(data).hexdigest() for name, data in files.items()})

    broken = []
    if scan["base_snapshot"] != base.digest:
        broken.append("base-snapshot-mismatch")
    if scan["work_package_id"] != work_package:
        broken.append("work-package-mismatch")
    for r in scan["files_read"]:
        if r["path"] not in base.files:
            broken.append(f"file-not-in-base:{r['path']}")
        elif r["sha256"] != base.files[r["path"]]:
            broken.append(f"file-hash-mismatch:{r['path']}")
    for number, s in enumerate(scan["searches"], 1):
        try:
            count, result = run_search(files, s["pattern"], s["scope"])
        except ValueError:
            broken.append(f"search-pattern:{number}")
            continue
        if count != s["count"]:
            broken.append(f"search-count:{number}")
        if result != s["result_sha256"]:
            broken.append(f"search-result:{number}")
    if broken:
        return Verdict("invalid", tuple(sorted(set(broken))), None, record_sha)

    changed = set(patch.changes)
    reach = {r["path"] for r in scan["reach_list"]} | {a["path"] for a in scan["amendments"]}  # an unchanged amendment names a reach-list path already
    explained = {a["path"] for a in scan["amendments"] if a["kind"] == "unchanged"}
    read = {r["path"] for r in scan["files_read"]}
    outside = sorted(changed - reach)
    unexplained = sorted(reach - changed - explained)
    unread = sorted(p for p in changed & reach if p in base.files and p not in read)
    reasons = [f"outside:{p}" for p in outside] + [f"unchanged-unexplained:{p}" for p in unexplained] + [f"unread:{p}" for p in unread]
    comparison = "outside" if outside else "unchanged-unexplained" if unexplained else "within"
    return Verdict("needs-evidence" if reasons else "accepted", tuple(reasons), comparison, record_sha)  # built in sorted order: outside, unchanged, unread
