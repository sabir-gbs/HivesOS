# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security triggers, fail-closed checking, loosening and the review gate: HIVESOS.md section 7.5, runtime eval RT-24.

Whether a change is security-sensitive is decided by code, never by a model. The triggers are declared in `policies/security-triggers.json`:
path globs and content patterns, each content pattern limited to the files in its own scope, so a typo fix in a document never matches. A check
reads the policy and the changed paths and lines and returns every match. It fails closed: a policy that is missing, unreadable or invalid, a diff
that cannot be read and a check that crashes all make the change security-sensitive, with the reason recorded and no policy hash claimed.

- `loosening` finds a policy that removes a trigger, a path, a pattern or part of a pattern's scope, and `loosening_problems` refuses it unless the
  owner recorded approval of that exact new policy file hash.
- `review_gate` requires, for a sensitive change, a completed `security-auditor` review of the exact final snapshot in addition to completed reviews
  by both `opus-auditor` and `sol-auditor`. A blocked reviewer is `BLOCKED` and no other role stands in for it.
- `adjudicator_for` and `check_adjudication` send a finding to the judge of the other provider, using the role registry.

Known limits (shortcuts), each with its upgrade path:
- Matching is by path glob and regular expression on changed lines. It does not parse code, so a risky call built from pieces is not seen. The
  security-auditor review is the second line.
- Content patterns are compiled with IGNORECASE and limited to 200 characters, which bounds but does not remove the cost of a bad pattern. The policy
  is owner-controlled, so a pattern is trusted not to backtrack badly.
- A narrowed regular expression cannot be recognised as narrower, so any pattern text that disappears counts as a narrowing and needs approval.
- Globs match forward-slash relative paths, case-insensitively. A caller on Windows must normalise separators first.
- The receipt section that lists matches, invocations and the policy hash is built by the audit loop (S6f), not here.
"""
from __future__ import annotations

import difflib
import functools
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Collection, Mapping, Sequence

from hivesos.registry import load_roles
from hivesos.store import ID_RE
from hivesos.workspace import SHA256

SELF_PATH = "policies/security-triggers.json"
MAX_PATTERN = 200
JUDGES = ("astra-judge", "fable-judge")
PRIMARY = ("opus-auditor", "sol-auditor")
SECURITY = "security-auditor"
REVIEW_STATUSES = ("completed", "blocked")


# ---- globs --------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=512)
def _glob(pattern: str) -> "re.Pattern[str]":
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.IGNORECASE | re.DOTALL)


def glob_match(pattern: str, path: str) -> bool:
    """Whether `path` (forward slashes) matches `pattern`: `*` and `?` stay in one folder, `**` crosses folders, and case is ignored."""
    if not (isinstance(pattern, str) and pattern and isinstance(path, str)):
        raise ValueError("a glob and a path are non-empty text")
    return _glob(pattern).fullmatch(path) is not None


# ---- the policy ---------------------------------------------------------------------------------


class PolicyError(Exception):
    """The policy file cannot be used. `reason` is a fixed word such as `policy-missing` or `policy-invalid:json`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ContentRule:
    pattern: str
    scope: tuple[str, ...]  # the files the pattern is applied to
    regex: "re.Pattern[str]" = field(compare=False, repr=False)


@dataclass(frozen=True)
class Trigger:
    id: str
    category: str
    paths: tuple[str, ...]
    content: tuple[ContentRule, ...]


@dataclass(frozen=True)
class Policy:
    version: int
    triggers: tuple[Trigger, ...]
    digest: str  # SHA-256 of the policy file's bytes


def _invalid(what: str) -> PolicyError:
    return PolicyError(f"policy-invalid:{what}")


def _texts(value: object, shape: str, item: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise _invalid(shape)
    if not all(isinstance(v, str) and v for v in value):
        raise _invalid(item)
    return tuple(value)


def _rule(raw: object) -> ContentRule:
    if not isinstance(raw, dict):
        raise _invalid("content-entry")
    if set(raw) != {"pattern", "in"}:
        raise _invalid("content-keys")
    scope = _texts(raw["in"], "content-in-type", "content-in")
    if not scope:
        raise _invalid("content-in")
    pattern = raw["pattern"]
    if not isinstance(pattern, str):
        raise _invalid("pattern")
    if not pattern:
        raise _invalid("pattern-empty")
    if len(pattern) > MAX_PATTERN:
        raise _invalid("pattern-long")
    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error:
        raise _invalid("pattern") from None
    return ContentRule(pattern, scope, regex)


def _trigger(raw: object) -> Trigger:
    if not isinstance(raw, dict):
        raise _invalid("trigger")
    if set(raw) != {"id", "category", "paths", "content"}:
        raise _invalid("trigger-keys")
    if not (isinstance(raw["id"], str) and ID_RE.fullmatch(raw["id"])):
        raise _invalid("trigger-id")
    if not (isinstance(raw["category"], str) and raw["category"]):
        raise _invalid("category")
    paths = _texts(raw["paths"], "paths", "path")
    if not isinstance(raw["content"], list):
        raise _invalid("content")
    content = tuple(_rule(r) for r in raw["content"])
    if not paths and not content:
        raise _invalid("empty-trigger")
    return Trigger(raw["id"], raw["category"], paths, content)


def load_policy(path: str | Path) -> Policy:
    """Read and check the policy file. Raises PolicyError with a fixed reason."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        raise PolicyError("policy-missing") from None
    except OSError:
        raise PolicyError("policy-unreadable") from None
    try:
        doc = json.loads(data.decode("utf-8"))
    except UnicodeDecodeError:
        raise _invalid("encoding") from None
    except ValueError:
        raise _invalid("json") from None
    if not isinstance(doc, dict):
        raise _invalid("object")
    if set(doc) != {"version", "triggers"}:
        raise _invalid("keys")
    if isinstance(doc["version"], bool) or not isinstance(doc["version"], int):
        raise _invalid("version-type")
    if doc["version"] != 1:
        raise _invalid("version")
    if not isinstance(doc["triggers"], list) or not doc["triggers"]:
        raise _invalid("triggers")
    triggers = tuple(_trigger(t) for t in doc["triggers"])
    if len({t.id for t in triggers}) != len(triggers):
        raise _invalid("duplicate-id")
    if not any(glob_match(g, SELF_PATH) for t in triggers for g in t.paths):
        raise _invalid("self-trigger")  # the policy must guard itself
    return Policy(1, triggers, hashlib.sha256(data).hexdigest())


# ---- diffs and the check ------------------------------------------------------------------------


@dataclass(frozen=True)
class FileDiff:
    path: str
    added: tuple[str, ...]
    removed: tuple[str, ...]


def _lines(data: bytes | None) -> list[str]:
    return [] if data is None or b"\0" in data else data.decode("utf-8", errors="replace").splitlines()


def diff_trees(old: Mapping[str, bytes], new: Mapping[str, bytes]) -> list[FileDiff]:
    """The changed lines of every changed file between two trees given as path -> bytes, sorted by path. A binary file has a path and no lines."""
    out = []
    for path in sorted(old.keys() | new.keys()):
        if old.get(path) == new.get(path):
            continue
        body = list(difflib.unified_diff(_lines(old.get(path)), _lines(new.get(path)), n=0, lineterm=""))[2:]
        out.append(FileDiff(path, tuple(x[1:] for x in body if x.startswith("+")), tuple(x[1:] for x in body if x.startswith("-"))))
    return out


@dataclass(frozen=True)
class Match:
    trigger: str
    category: str
    path: str
    kind: str  # path or content
    pattern: str  # the glob or the regular expression that matched


@dataclass(frozen=True)
class Check:
    sensitive: bool
    matches: tuple[Match, ...]
    reasons: tuple[str, ...]  # why the check fell back to sensitive, or who marked the change
    policy_sha256: str | None  # None when no policy was read


def check(policy: str | Path | Policy, diffs: Sequence[FileDiff], *, marked_by: Sequence[str] = ()) -> Check:
    """Whether a change is security-sensitive. Never raises for a bad policy, a bad diff or a crash: those make the change sensitive."""
    if isinstance(marked_by, str) or not isinstance(marked_by, (list, tuple)) or not all(isinstance(m, str) and m for m in marked_by):
        raise ValueError("marked_by is a list of who marked the change")
    marks = tuple(sorted(f"marked:{m}" for m in set(marked_by)))
    try:
        pol = policy if isinstance(policy, Policy) else load_policy(policy)
    except PolicyError as err:
        return Check(True, (), (err.reason, *marks), None)
    if not isinstance(diffs, (list, tuple)) or not all(isinstance(d, FileDiff) and isinstance(d.path, str) for d in diffs):
        return Check(True, (), ("diff-unreadable", *marks), pol.digest)
    try:
        found = set()
        for d in diffs:
            for t in pol.triggers:
                found.update(Match(t.id, t.category, d.path, "path", g) for g in t.paths if glob_match(g, d.path))
                for rule in t.content:
                    if any(glob_match(g, d.path) for g in rule.scope) and any(rule.regex.search(line) for line in (*d.added, *d.removed)):
                        found.add(Match(t.id, t.category, d.path, "content", rule.pattern))
    except Exception:
        return Check(True, (), ("check-error", *marks), pol.digest)
    matches = tuple(sorted(found, key=lambda m: (m.trigger, m.path, m.kind, m.pattern)))
    return Check(bool(matches) or bool(marks), matches, marks, pol.digest)


# ---- loosening ----------------------------------------------------------------------------------


def loosening(old: Policy, new: Policy) -> list[str]:
    """Every way `new` checks less than `old`: a removed trigger, path, pattern, or a pattern applied to fewer files. Sorted and once each."""
    reasons = set()
    by_id = {t.id: t for t in new.triggers}
    for t in old.triggers:
        other = by_id.get(t.id)
        if other is None:
            reasons.add(f"trigger-removed:{t.id}")
            continue
        if set(t.paths) - set(other.paths):
            reasons.add(f"paths-narrowed:{t.id}")
        rules = {r.pattern: r for r in other.content}
        for rule in t.content:
            kept = rules.get(rule.pattern)
            if kept is None:
                reasons.add(f"patterns-narrowed:{t.id}")
            elif set(rule.scope) - set(kept.scope):
                reasons.add(f"scope-narrowed:{t.id}")
    return sorted(reasons)


def loosening_problems(old: Policy, new: Policy, *, approved: Collection[str]) -> list[str]:
    """[] when `new` does not loosen `old`, or the owner recorded approval of this exact policy file hash. Otherwise `needs-owner-approval` and every way."""
    if isinstance(approved, str) or not isinstance(approved, (set, frozenset, list, tuple)) or not all(isinstance(h, str) and SHA256.fullmatch(h) for h in approved):
        raise ValueError("approved is a collection of policy file hashes")
    reasons = loosening(old, new)
    return [] if not reasons or new.digest in approved else sorted(["needs-owner-approval", *reasons])


# ---- review gate and adjudication ---------------------------------------------------------------


@dataclass(frozen=True)
class Review:
    role: str
    invocation: str
    snapshot: str
    status: str  # completed or blocked


@dataclass(frozen=True)
class Gate:
    status: str  # ok or BLOCKED
    reasons: tuple[str, ...]


def check_reviews(reviews: Sequence[Review]) -> None:
    """Raises ValueError unless every review has a role, an invocation id, a SHA-256 snapshot and a known status."""
    if not isinstance(reviews, (list, tuple)):
        raise ValueError("reviews must be a list")
    for r in reviews:
        if not (isinstance(r, Review) and isinstance(r.role, str) and r.role and isinstance(r.invocation, str) and ID_RE.fullmatch(r.invocation)
                and isinstance(r.snapshot, str) and SHA256.fullmatch(r.snapshot) and r.status in REVIEW_STATUSES):
            raise ValueError("a review needs a role, an invocation id, a SHA-256 snapshot and a status of " + " or ".join(REVIEW_STATUSES))


def review_gate(result: Check, reviews: Sequence[Review], *, snapshot: str) -> Gate:
    """Whether a security-sensitive change has the reviews section 7.5 requires on the exact final `snapshot`. A change that is not sensitive needs none."""
    if not (isinstance(snapshot, str) and SHA256.fullmatch(snapshot)):
        raise ValueError("the snapshot must be a SHA-256 hex digest")
    check_reviews(reviews)
    if not result.sensitive:
        return Gate("ok", ())

    def done(role: str) -> bool:
        return any(r.role == role and r.snapshot == snapshot and r.status == "completed" for r in reviews)

    reasons = []
    if not done(SECURITY):
        mine = [r for r in reviews if r.role == SECURITY]
        if any(r.snapshot == snapshot and r.status == "blocked" for r in mine):
            reasons.append("security-review-blocked")
        elif mine:
            reasons.append("security-review-stale")
        else:
            reasons.append("security-review-missing")
    reasons += [f"primary-review-missing:{role}" for role in PRIMARY if not done(role)]
    return Gate("BLOCKED", tuple(sorted(reasons))) if reasons else Gate("ok", ())


def _provider(role: str, roles: Mapping[str, str]) -> str:
    if role not in roles:
        raise ValueError(f"unknown role: {role!r}")
    return roles[role]


def adjudicator_for(reviewer: str, roles: Mapping[str, str] | None = None) -> str:
    """The judge whose provider differs from the reviewer's."""
    table = roles or {r.id: r.provider for r in load_roles()}
    provider = _provider(reviewer, table)
    return next(j for j in JUDGES if _provider(j, table) != provider)


def check_adjudication(reviewer: str, judge: str, roles: Mapping[str, str] | None = None) -> list[str]:
    """[] when `judge` is a judge of the other provider, else `judge-same-provider`."""
    table = roles or {r.id: r.provider for r in load_roles()}
    if judge not in JUDGES:
        raise ValueError(f"not a judge role: {judge!r}")
    return [] if _provider(judge, table) != _provider(reviewer, table) else ["judge-same-provider"]
