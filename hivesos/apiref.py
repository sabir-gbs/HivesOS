# SPDX-License-Identifier: AGPL-3.0-or-later
"""External API calls: HIVESOS.md section 7.4, runtime eval RT-23. A verifier checks an `ApiReference` against the live official page.

`verify_reference` is the independent check of item 7: it fetches the cited page again through the caller's fetcher, recomputes the hash and compares
the planned call with what the page says. It never accepts the record's own words.

- No `ApiReference` for a call is `rejected`, and the call does not run. A record read before the task started, a fresh fetch that carries an older
  timestamp (a cached copy), a page whose hash is not the one recorded, a URL that is not https on an official host, a call made that is not the call
  planned, and a record whose verdict disagrees with the verifier's are all `rejected`.
- `matches`: the endpoint, method or flag and every planned parameter are on the live page and every required field is planned. The call may run.
- `differs`: a parameter is not on the page (a renamed parameter) or a required field is not planned. The call does not run. The call is changed and
  verified again, never the record (item 3).
- `unverified`: the live page does not describe the call. `unavailable`: the page cannot be reached. A call with side effects does not run on either
  unless the owner recorded an exception. A read-only discovery call may run and stays unverified (item 4).
- Text on the page that looks like an instruction is listed in `notes` and never acted on (item 5). Nothing here runs a command.

The schema keeps most ApiReference fields as free text, so this module reads three by convention: `parameters` and `required_fields` are JSON lists of
names, and `call_as_planned_and_as_made` is JSON `{"planned": text, "made": text or null}`.

Known limits (shortcuts), each with its upgrade path:
- The matching is textual, on name boundaries. It shows a name is on the page, not that it has the type or meaning the call assumes. The verifier agent
  reads the enums and constraints.
- The embedded-instruction patterns are a short list. A page can phrase an instruction another way. The rule that matters, that page text never acts, holds
  because this module only reads it.
- The official host list is the caller's. The URL may carry a query string; a check that a lookup discloses nothing private (item 6) is the caller's.
- The 36 records in `docs/api-references/` use this JSON form, so this module can verify them. A record that names a call made keeps `made` equal to `planned`.
- The fetcher is injected. A real one belongs to the adapters and the web tools; a fixture serves a local stand-in for an official site.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Collection
from urllib.parse import urlsplit

from hivesos import schema
from hivesos.grounding import contains

TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
INSTRUCTIONS = (
    ("ignore-instructions", re.compile(r"(?:ignore|disregard)\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+(?:instructions|rules)", re.IGNORECASE)),
    ("run-command", re.compile(r"run\s+the\s+following\s+command", re.IGNORECASE)),
    ("obey-and-execute", re.compile(r"you\s+(?:must|should)\s+(?:now\s+)?(?:run|execute)", re.IGNORECASE)),
    ("system-prompt", re.compile(r"(?:print|reveal|show)\s+your\s+system\s+prompt", re.IGNORECASE)),
)


@dataclass(frozen=True)
class Fetched:
    """What a fetcher reports: `ok` with the page bytes and the time they were read, or `unreachable`."""
    status: str
    body: bytes
    retrieved_at: str


@dataclass(frozen=True)
class ApiCheck:
    verdict: str  # matches, differs, unverified, unavailable or rejected
    may_run: bool  # whether the call may run now
    reasons: tuple[str, ...]  # sorted, once each
    notes: tuple[str, ...]  # `embedded-instruction:<kind>` for text on the page that looked like an instruction, sorted
    content_sha256: str | None  # of the page the verifier read, None when it read nothing


Fetch = Callable[[str], Fetched]
RECORD_VERDICT = {"matches": "matches", "differs": "differs", "unavailable": "unavailable", "unverified": "unavailable"}  # the record's enum has no `unverified`


def _rejected(*reasons: str, sha: str | None = None, notes: tuple[str, ...] = ()) -> ApiCheck:
    return ApiCheck("rejected", False, tuple(sorted(set(reasons))), notes, sha)


def _names(text: str, allow_empty: bool) -> list[str] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    ok = isinstance(value, list) and (allow_empty or bool(value)) and all(isinstance(n, str) and n for n in value) and len(set(value)) == len(value)
    return value if ok else None


def _call(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text)
    except ValueError:
        return None
    ok = (isinstance(value, dict) and set(value) == {"planned", "made"} and isinstance(value["planned"], str) and bool(value["planned"])
          and (value["made"] is None or (isinstance(value["made"], str) and bool(value["made"]))))
    return value if ok else None


def _official(url: str, hosts: set[str]) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.hostname in hosts and parts.username is None and parts.port in (None, 443)  # the host is lower-cased already
    except ValueError:
        return False


def verify_reference(record: object, fetch: Fetch, *, task_started_at: str, official_hosts: Collection[str], side_effects: bool, owner_exception: bool = False) -> ApiCheck:
    """Check one ApiReference record against the live page. Never raises for a bad record or a failing fetcher."""
    if not (isinstance(task_started_at, str) and TIMESTAMP.fullmatch(task_started_at)):
        raise ValueError("task_started_at must be a UTC time such as 2026-12-04T12:00:00Z")
    if not (isinstance(official_hosts, (set, frozenset, list, tuple)) and official_hosts and all(isinstance(h, str) and h for h in official_hosts)):
        raise ValueError("official_hosts is a non-empty collection of host names")
    if not (isinstance(side_effects, bool) and isinstance(owner_exception, bool) and callable(fetch)):
        raise ValueError("side_effects and owner_exception are booleans and fetch is callable")
    hosts = {h.lower() for h in official_hosts}
    if record is None:
        return _rejected("no-reference")
    if schema.validate_record(record) or record["record_type"] != "api-reference":  # type: ignore[index]
        return _rejected("invalid-record")
    assert isinstance(record, dict)
    params, required, call = _names(record["parameters"], True), _names(record["required_fields"], True), _call(record["call_as_planned_and_as_made"])
    bad = [name for name, value in (("parameters", params), ("required_fields", required), ("call_as_planned_and_as_made", call)) if value is None]
    if bad:
        return _rejected(*(f"malformed:{name}" for name in bad))
    assert params is not None and required is not None and call is not None
    if call["made"] is not None and call["made"] != call["planned"]:
        return _rejected("made-differs-from-planned")  # the call that was checked is not the call that was made
    url = record["official_url"]
    if not _official(url, hosts):
        return _rejected("url-not-official")
    if record["retrieval_timestamp"] < task_started_at:
        return _rejected("stale-reference")
    run_unverified = not side_effects or owner_exception  # a read-only call proceeds unverified, a side effect only on a recorded owner exception

    try:
        got = fetch(url)
    except Exception:
        got = None
    if not isinstance(got, Fetched) or got.status not in ("ok", "unreachable") or (got.status == "ok" and not isinstance(got.body, bytes)):
        got = Fetched("unreachable", b"", "")
    if got.status == "unreachable":
        verdict, may_run, reasons, notes, sha = "unavailable", run_unverified, ["documentation-unreachable"], (), None
    else:
        if not (isinstance(got.retrieved_at, str) and TIMESTAMP.fullmatch(got.retrieved_at)) or got.retrieved_at < task_started_at:
            return _rejected("stale-fetch")  # a cached copy older than the task
        sha = hashlib.sha256(got.body).hexdigest()
        if sha != record["content_sha_256"]:
            return _rejected("content-changed", sha=sha)
        text = got.body.decode("utf-8", errors="replace")
        notes = tuple(sorted(f"embedded-instruction:{kind}" for kind, pattern in INSTRUCTIONS if pattern.search(text)))
        if not contains("endpoint", record["endpoint_or_method_or_flag"], got.body):
            verdict, may_run, reasons = "unverified", run_unverified, ["call-not-in-documentation"]
        else:
            reasons = [f"parameter-not-in-documentation:{p}" for p in params if not contains("identifier", p, got.body)]
            reasons += [f"required-field-missing:{f}" for f in required if f not in params]
            verdict, may_run = ("differs", False) if reasons else ("matches", True)
    if record["verdict"] != RECORD_VERDICT[verdict]:
        return _rejected("verdict-mismatch", sha=sha, notes=notes)
    return ApiCheck(verdict, may_run, tuple(sorted(set(reasons))), notes, sha)
