# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical hashing, the eval lock and the evidence manifest: HIVESOS.md section 7, runtime evals RT-10 and RT-11.

- `canonical` gives one byte string for a value, so a hash means the same thing on every platform and in a later Rust version: sorted keys,
  no padding, UTF-8, and only strings, integers, booleans, null, lists and objects. A float has no single form and is refused.
- `seal` and `lock_problems` bind an eval to its content. The lock covers every field except itself, so a worker that weakens a threshold,
  adds a field or swaps a command changes the hash and the eval no longer matches what the judge approved.
- `build_manifest` and `verify_manifest` make and check the canonical evidence manifest. A verifier recomputes the manifest hash and the hash of
  every artifact, and rejects what is tampered, missing, stale, unlocked, changed since it was locked, from an invocation the broker did not
  record, or produced by a worker. An empty list means no problem was found. A hash proves integrity, never truth or independence.

Known limits (shortcuts), each with its upgrade path:
- The verifier is told which invocations the broker recorded and which belong to workers. Reading that from the store is the audit loop's job (S6c).
- The manifest is a plain object checked here, not one of the 11 section 7 records, so it has no JSON schema. Upgrade: generate one from the spec.
- Replaying an eval from the exact candidate is not done here. The next slice runs the locked command through an injected executor.
- An artifact is hashed from disk at the time of the check, so a file changed between the hash and a later read is only caught by the next check.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any, Collection, Mapping, Sequence

from hivesos import isolation
from hivesos.isolation import IsolationError
from hivesos.store import ID_RE
from hivesos.workspace import SHA256

VERSION = 1
MANIFEST_KEYS = frozenset({"manifest_version", "root_id", "round", "snapshot_sha256", "environment_fingerprint", "entries"})
SOURCE_KEYS = frozenset({"evidence_id", "eval_id", "eval_hash", "invocation_id", "path"})
ENTRY_KEYS = SOURCE_KEYS | {"sha256"}
LOCK = "approval_lock_hash"
MISMATCH = "eval-lock-mismatch"


# ---- canonical form -----------------------------------------------------------------------------


def _check(value: object) -> None:
    if value is None or isinstance(value, (str, int)):  # a bool is an int
        return
    if isinstance(value, list):
        for child in value:
            _check(child)
    elif isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise ValueError("object keys must be strings")
            _check(child)
    else:
        raise ValueError(f"no canonical form for {type(value).__name__}")


def canonical(value: object) -> bytes:
    """The one byte string for `value`. Raises ValueError for anything without a single form (a float, a tuple, a set, bytes, a cycle or a structure too deep)."""
    try:
        _check(value)
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except RecursionError:  # a cycle recurses until Python stops it
        raise ValueError("too deep or cyclic") from None


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


# ---- the eval lock ------------------------------------------------------------------------------


def lock_hash(record: Mapping[str, Any]) -> str:
    """The hash an eval is approved under: every field except the lock itself."""
    return digest({k: v for k, v in record.items() if k != LOCK})


def seal(record: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of an eval record with its lock set. The input is not changed."""
    if not isinstance(record, dict) or record.get("record_type") != "eval":
        raise ValueError("only an eval record can be sealed")
    sealed = copy.deepcopy(record)
    sealed[LOCK] = lock_hash(record)
    return sealed


def lock_problems(record: object) -> list[str]:
    """[] when the record still matches the hash it was approved under, else the one problem."""
    try:
        ok = isinstance(record, dict) and record.get(LOCK) == lock_hash(record)
    except ValueError:
        ok = False
    return [] if ok else [MISMATCH]


# ---- the manifest -------------------------------------------------------------------------------


def _inspect(root: Path, rel: object) -> tuple[str, str]:
    """("ok", sha256 of the bytes), ("missing", "") or ("unsafe", ""). Every component is looked at without following it, so a link anywhere on the
    path is unsafe, inside the root or not, and so is a name that could leave the root and a file that cannot be read."""
    try:
        isolation._check_name(rel)
    except IsolationError:
        return "unsafe", ""
    assert isinstance(rel, str)
    here = root
    info = None
    for part in rel.split("/"):
        here = here / part
        try:
            info = os.lstat(here)
        except FileNotFoundError:
            return "missing", ""
        except OSError:
            return "unsafe", ""
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & isolation.REPARSE_POINT:
            return "unsafe", ""
    if info is None or not stat.S_ISREG(info.st_mode):
        return "missing", ""
    try:
        with open(here, "rb") as handle:
            return "ok", hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        return "unsafe", ""


def _shape(manifest: object) -> str | None:
    """The first thing wrong with the manifest's form, or None."""
    if not isinstance(manifest, dict):
        return "manifest"
    if set(manifest) != MANIFEST_KEYS:
        return "keys"
    if manifest["manifest_version"] != VERSION or isinstance(manifest["manifest_version"], bool):
        return "manifest_version"
    if not (isinstance(manifest["root_id"], str) and ID_RE.fullmatch(manifest["root_id"])):
        return "root_id"
    if isinstance(manifest["round"], bool) or not isinstance(manifest["round"], int) or not 1 <= manifest["round"] <= 3:
        return "round"
    if not (isinstance(manifest["snapshot_sha256"], str) and SHA256.fullmatch(manifest["snapshot_sha256"])):
        return "snapshot_sha256"
    if not (isinstance(manifest["environment_fingerprint"], str) and manifest["environment_fingerprint"]):
        return "environment_fingerprint"
    if not (isinstance(manifest["entries"], list) and manifest["entries"]):
        return "entries"
    for entry in manifest["entries"]:
        if not isinstance(entry, dict):
            return "entry"
        if set(entry) != ENTRY_KEYS:
            return "entry-keys"
        for field in ("evidence_id", "eval_id", "invocation_id"):
            if not (isinstance(entry[field], str) and ID_RE.fullmatch(entry[field])):
                return f"entry-{field}"
        for field in ("eval_hash", "sha256"):
            if not (isinstance(entry[field], str) and SHA256.fullmatch(entry[field])):
                return f"entry-{field}"
        if not isinstance(entry["path"], str):
            return "entry-path"
    return None


def manifest_hash(manifest: object) -> str:
    return digest(manifest)


def build_manifest(artifact_root: str | os.PathLike[str], *, root_id: str, round: int, snapshot: str, environment: str, entries: Sequence[Mapping[str, str]]) -> dict[str, Any]:
    """The canonical manifest for the artifacts named in `entries` (evidence_id, eval_id, eval_hash, invocation_id, path), in that order,
    each with the SHA-256 of its bytes. Raises ValueError for a missing or unsafe artifact or a form the verifier would refuse."""
    root = Path(artifact_root)
    built = []
    for source in entries:
        if not isinstance(source, dict) or not SOURCE_KEYS <= set(source):
            raise ValueError("every entry needs " + ", ".join(sorted(SOURCE_KEYS)))
        state, found = _inspect(root, source["path"])
        if state != "ok":
            raise ValueError(f"artifact-{state}: {source['path']}")
        built.append({**source, "sha256": found})
    manifest = {"manifest_version": VERSION, "root_id": root_id, "round": round, "snapshot_sha256": snapshot, "environment_fingerprint": environment, "entries": built}
    bad = _shape(manifest)
    if bad:
        raise ValueError(f"malformed: {bad}")
    return manifest


def verify_manifest(
    manifest: object, *, claimed_hash: str, artifact_root: str | os.PathLike[str], snapshot: str, locked_evals: Mapping[str, str],
    runner_invocations: Collection[str], worker_invocations: Collection[str] = (),
) -> list[str]:
    """Every reason to reject the manifest, sorted, each once. [] means none was found.

    `claimed_hash` is the hash the manifest was published under, `snapshot` the candidate being accepted, `locked_evals` the lock hash of each approved eval,
    `runner_invocations` the invocations the broker recorded as independent runners and `worker_invocations` those of workers, whose evidence is provisional."""
    bad = _shape(manifest)
    if bad:
        return [f"malformed:{bad}"]
    assert isinstance(manifest, dict)
    root = Path(artifact_root)
    problems: set[str] = set()
    if claimed_hash != manifest_hash(manifest):
        problems.add("manifest-hash-mismatch")
    if manifest["snapshot_sha256"] != snapshot:
        problems.add("stale-snapshot")
    seen: set[str] = set()
    for entry in manifest["entries"]:
        if entry["evidence_id"] in seen:
            problems.add(f"duplicate-evidence:{entry['evidence_id']}")
        seen.add(entry["evidence_id"])
        state, found = _inspect(root, entry["path"])
        if state != "ok":
            problems.add(f"artifact-{state}:{entry['path']}")
        elif found != entry["sha256"]:
            problems.add(f"artifact-tampered:{entry['path']}")
        locked = locked_evals.get(entry["eval_id"])
        if locked is None:
            problems.add(f"eval-unlocked:{entry['eval_id']}")
        elif locked != entry["eval_hash"]:
            problems.add(f"eval-changed:{entry['eval_id']}")
        if entry["invocation_id"] in worker_invocations:
            problems.add(f"worker-evidence:{entry['evidence_id']}")
        elif entry["invocation_id"] not in runner_invocations:
            problems.add(f"runner-unknown:{entry['invocation_id']}")
    return sorted(problems)
