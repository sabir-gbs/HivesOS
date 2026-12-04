# SPDX-License-Identifier: AGPL-3.0-or-later
"""Durable state store: root-task leases, fencing tokens, idempotent launch intents, append-only events.

HIVESOS.md section 5. One SQLite file in WAL mode. Every mutation is a BEGIN IMMEDIATE transaction that
writes its state change and its event together, so a crash leaves both or neither.

Model
- A request is a launch intent keyed by (root, work package, attempt, invocation). It is queued, granted or denied.
- A granted request owns one lease. A lease holds a slot until release() with confirmed termination.
- Every lease has a fencing token from one global counter. Only the holder of the current token may mutate it;
  takeover() and quarantine issue a higher token, which fences the old holder.
- Leases never expire on elapsed time. Unknown executions are quarantined as `reconciling` and need an operator.

Limits (shortcuts):
- One broker per machine. begin_session() bumps a global epoch at broker start; leases with no handle from an
  older epoch are quarantined. Two live brokers on one file would quarantine each other's launches.
- The queue is a single FIFO across roots with children first. dispatch() is O(Q) indexed lookups per call.
- No hash chain on events: append-only is enforced by triggers, not by tamper evidence.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Callable, Iterator, Literal

from hivesos.registry import Role, load_roles

HARD_CEILING = 12  # spec section 1: live subagents per root task
MAX_DEPTH = 2  # spec section 5: depth below the main orchestrator
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
SCOPE_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,127}$")
NOTE_KIND = re.compile(r"^broker-[a-z][a-z-]{0,63}$")
PURPOSES = ("work", "independent-review")
PROVIDER_SCOPE = {"Claude Code": "claude-code", "Codex": "codex"}
TERMINAL = ("completed", "failed", "timed-out", "cancelled", "blocked")
# `queued` from the spec's state list lives in the requests table, not on a lease.
LIVE_STATES = (
    "reserved", "starting", "running", "waiting-on-dependency", "health-checking",
    "rate-limited", "checkpointing", "reconciling",
)
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "reserved": ("starting", "reconciling"),
    "starting": ("running", "reconciling"),
    "running": ("waiting-on-dependency", "health-checking", "rate-limited", "checkpointing", "reconciling"),
    "waiting-on-dependency": ("running", "reconciling"),
    "health-checking": ("running", "rate-limited", "reconciling"),
    "rate-limited": ("running", "reconciling"),
    "checkpointing": ("running", "reconciling"),
    "reconciling": ("running",),
}


class StaleFence(Exception):
    """The caller's fencing token is not the lease's current token."""


class InvalidTransition(Exception):
    """The lease is not in a state that allows the operation."""


class ReleaseDenied(Exception):
    """Termination was not confirmed, so the slot stays held."""


class UnknownLease(KeyError):
    """No lease with that id."""


@dataclass(frozen=True)
class Lease:
    lease_id: int
    request_id: int
    root_id: str
    work_package: str
    role: str
    provider: str
    purpose: str
    depth: int
    parent_lease_id: int | None
    state: str
    fencing_token: int
    handle: str | None
    epoch: int
    holds_slot: bool
    final_state: str | None


@dataclass(frozen=True)
class Outcome:
    status: Literal["granted", "queued", "denied"]
    lease: Lease | None = None
    reason: str | None = None
    request_id: int = 0
    existing: bool = False


_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT OR IGNORE INTO meta VALUES ('fence', 0), ('epoch', 0);
CREATE TABLE IF NOT EXISTS roots(
  root_id TEXT PRIMARY KEY,
  max_live INTEGER NOT NULL CHECK (max_live BETWEEN 1 AND {HARD_CEILING}),
  deadline_utc TEXT, created_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS limits(scope TEXT PRIMARY KEY, max_live INTEGER NOT NULL CHECK (max_live >= 0));
CREATE TABLE IF NOT EXISTS requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  idem_key TEXT NOT NULL UNIQUE,
  root_id TEXT NOT NULL REFERENCES roots(root_id),
  work_package TEXT NOT NULL, attempt INTEGER NOT NULL, invocation_id TEXT NOT NULL,
  role TEXT NOT NULL, provider TEXT NOT NULL,
  purpose TEXT NOT NULL CHECK (purpose IN ('work', 'independent-review')),
  parent_lease_id INTEGER, depth INTEGER NOT NULL, resources TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('queued', 'granted', 'denied')),
  lease_id INTEGER, reason TEXT, created_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leases(
  lease_id INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id INTEGER NOT NULL UNIQUE REFERENCES requests(id),
  root_id TEXT NOT NULL REFERENCES roots(root_id),
  work_package TEXT NOT NULL, role TEXT NOT NULL, provider TEXT NOT NULL, purpose TEXT NOT NULL,
  depth INTEGER NOT NULL, parent_lease_id INTEGER,
  state TEXT NOT NULL CHECK (state IN ({", ".join(repr(s) for s in LIVE_STATES + TERMINAL)})),
  fencing_token INTEGER NOT NULL, handle TEXT, epoch INTEGER NOT NULL,
  holds_slot INTEGER NOT NULL CHECK (holds_slot IN (0, 1)),
  final_state TEXT, created_utc TEXT NOT NULL, updated_utc TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lease_resources(
  lease_id INTEGER NOT NULL REFERENCES leases(lease_id), resource TEXT NOT NULL,
  PRIMARY KEY (lease_id, resource));
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT NOT NULL, root_id TEXT, lease_id INTEGER,
  kind TEXT NOT NULL, payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_leases_root_held ON leases(root_id, holds_slot);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status, root_id);
CREATE INDEX IF NOT EXISTS idx_lease_resources ON lease_resources(resource);
CREATE INDEX IF NOT EXISTS idx_events_root ON events(root_id, seq);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS fence_monotonic BEFORE UPDATE OF fencing_token ON leases
  WHEN NEW.fencing_token <= OLD.fencing_token
  BEGIN SELECT RAISE(ABORT, 'fencing token must increase'); END;
"""


@cache
def _roles() -> dict[str, Role]:
    return {r.id: r for r in load_roles()}


def _check_id(value: str, what: str) -> None:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValueError(f"invalid {what}: {value!r}")


def _lease(row: sqlite3.Row) -> Lease:
    d = dict(row)
    d.pop("created_utc"), d.pop("updated_utc")
    d["holds_slot"] = bool(d["holds_slot"])
    return Lease(**d)


class Store:
    def __init__(self, path: str | Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        if not self._conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'events'").fetchone():
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # ---- plumbing -------------------------------------------------------------------------------

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def _now(self) -> datetime:
        return self._clock().astimezone(timezone.utc)

    def now(self) -> datetime:
        """The store's clock, in UTC. Whoever sets a time that must survive a restart uses this one, so tests and the store agree."""
        return self._now()

    def _emit(self, c: sqlite3.Connection, root_id: str | None, lease_id: int | None, kind: str, **payload: Any) -> None:
        c.execute(
            "INSERT INTO events(ts_utc, root_id, lease_id, kind, payload) VALUES (?, ?, ?, ?, ?)",
            (self._now().isoformat(), root_id, lease_id, kind, json.dumps(payload, sort_keys=True)),
        )

    @staticmethod
    def _next_token(c: sqlite3.Connection) -> int:
        c.execute("UPDATE meta SET value = value + 1 WHERE key = 'fence'")
        return int(c.execute("SELECT value FROM meta WHERE key = 'fence'").fetchone()[0])

    @staticmethod
    def _epoch(c: sqlite3.Connection) -> int:
        return int(c.execute("SELECT value FROM meta WHERE key = 'epoch'").fetchone()[0])

    @staticmethod
    def _row(c: sqlite3.Connection, lease_id: int) -> sqlite3.Row:
        row = c.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        if row is None:
            raise UnknownLease(lease_id)
        return row

    @staticmethod
    def _fenced(row: sqlite3.Row, token: int) -> None:
        if row["fencing_token"] != token:
            raise StaleFence(f"lease {row['lease_id']}: token {token} is not current")

    def _past_deadline(self, root: sqlite3.Row) -> bool:
        return root["deadline_utc"] is not None and self._now() >= datetime.fromisoformat(root["deadline_utc"])

    # ---- setup ----------------------------------------------------------------------------------

    def begin_session(self) -> int:
        """Call once when the broker starts. Returns the new epoch."""
        with self._tx() as c:
            c.execute("UPDATE meta SET value = value + 1 WHERE key = 'epoch'")
            epoch = self._epoch(c)
            self._emit(c, None, None, "session-begun", epoch=epoch)
        return epoch

    def create_root(self, root_id: str, *, max_live: int = HARD_CEILING, deadline: datetime | None = None) -> None:
        _check_id(root_id, "root id")
        if not 1 <= max_live <= HARD_CEILING:
            raise ValueError(f"max_live must be 1..{HARD_CEILING}")
        with self._tx() as c:
            try:
                c.execute(
                    "INSERT INTO roots(root_id, max_live, deadline_utc, created_utc) VALUES (?, ?, ?, ?)",
                    (root_id, max_live, deadline.astimezone(timezone.utc).isoformat() if deadline else None, self._now().isoformat()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"root already exists: {root_id}") from exc
            self._emit(c, root_id, None, "root-created", max_live=max_live)

    def set_limit(self, scope: str, max_live: int) -> None:
        """Limit live leases for 'machine', 'provider:<name>' or any resource such as 'desktop:main'. Unset means unlimited.
        Raising a limit grants the queued requests it now admits; lowering one never ends a lease."""
        if not SCOPE_RE.fullmatch(scope) or max_live < 0:
            raise ValueError("invalid limit")
        with self._tx() as c:
            c.execute("INSERT OR REPLACE INTO limits(scope, max_live) VALUES (?, ?)", (scope, max_live))
            self._emit(c, None, None, "limit-set", scope=scope, max_live=max_live)
            self._dispatch(c)  # a higher limit may admit requests that were queued behind it

    # ---- launch intents -------------------------------------------------------------------------

    def acquire(
        self, root_id: str, *, work_package: str, attempt: int, invocation_id: str, role: str,
        parent_lease_id: int | None = None, purpose: str = "work", resources: tuple[str, ...] = (),
    ) -> Outcome:
        """Persist a launch intent and grant, queue or deny it atomically. Retrying the same key is safe."""
        for value, what in ((root_id, "root id"), (work_package, "work package"), (invocation_id, "invocation id")):
            _check_id(value, what)
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
            raise ValueError("attempt must be an integer >= 1")
        if purpose not in PURPOSES:
            raise ValueError(f"unknown purpose: {purpose!r}")
        if role not in _roles():
            raise ValueError(f"unknown role: {role!r}")
        if not all(SCOPE_RE.fullmatch(r) for r in resources):
            raise ValueError("invalid resource scope")
        provider = PROVIDER_SCOPE[_roles()[role].provider]
        key = "|".join((root_id, work_package, str(attempt), invocation_id))
        with self._tx() as c:
            seen = c.execute("SELECT * FROM requests WHERE idem_key = ?", (key,)).fetchone()
            if seen:
                return self._outcome(c, seen, existing=True)
            root = c.execute("SELECT * FROM roots WHERE root_id = ?", (root_id,)).fetchone()
            if root is None:
                raise ValueError(f"unknown root: {root_id}")
            depth, reason = 1, None
            if parent_lease_id is not None:
                parent = c.execute("SELECT * FROM leases WHERE lease_id = ?", (parent_lease_id,)).fetchone()
                if parent is None or parent["root_id"] != root_id or not parent["holds_slot"]:
                    reason = "parent-not-live"
                elif parent["depth"] + 1 > MAX_DEPTH:
                    reason = "max-depth"
                else:
                    depth = parent["depth"] + 1
            if reason is None and self._past_deadline(root):
                reason = "root-deadline"
            if reason is None and self._duplicate(c, root_id, work_package, role, purpose):
                reason = "duplicate-work-package"
            rid = c.execute(
                "INSERT INTO requests(idem_key, root_id, work_package, attempt, invocation_id, role, provider, purpose,"
                " parent_lease_id, depth, resources, status, reason, created_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, root_id, work_package, attempt, invocation_id, role, provider, purpose, parent_lease_id, depth,
                 json.dumps(sorted(set(resources))), "denied" if reason else "queued", reason, self._now().isoformat()),
            ).lastrowid
            if reason:
                self._emit(c, root_id, None, "request-denied", request_id=rid, reason=reason, work_package=work_package)
            else:
                self._dispatch(c)
                if c.execute("SELECT status FROM requests WHERE id = ?", (rid,)).fetchone()[0] == "queued":
                    self._emit(c, root_id, None, "request-queued", request_id=rid, work_package=work_package)
            return self._outcome(c, c.execute("SELECT * FROM requests WHERE id = ?", (rid,)).fetchone(), existing=False)

    @staticmethod
    def _duplicate(c: sqlite3.Connection, root_id: str, wp: str, role: str, purpose: str) -> bool:
        cond, extra = ("purpose = 'work'", ()) if purpose == "work" else ("purpose = 'independent-review' AND role = ?", (role,))
        sql = (
            f"SELECT 1 FROM leases WHERE root_id = ? AND work_package = ? AND holds_slot = 1 AND {cond} UNION ALL "
            f"SELECT 1 FROM requests WHERE root_id = ? AND work_package = ? AND status = 'queued' AND {cond} LIMIT 1"
        )
        return c.execute(sql, (root_id, wp, *extra, root_id, wp, *extra)).fetchone() is not None

    def _outcome(self, c: sqlite3.Connection, req: sqlite3.Row, *, existing: bool) -> Outcome:
        if req["status"] == "granted":
            return Outcome("granted", _lease(self._row(c, req["lease_id"])), None, req["id"], existing)
        if req["status"] == "denied":
            return Outcome("denied", None, req["reason"], req["id"], existing)
        return Outcome("queued", None, None, req["id"], existing)

    # ---- dispatch -------------------------------------------------------------------------------

    def _dispatch(self, c: sqlite3.Connection) -> list[Lease]:
        """Grant every admissible queued request: children first, then FIFO. Grants only consume capacity,
        so one ordered pass is enough."""
        granted: list[Lease] = []
        for req in c.execute("SELECT * FROM requests WHERE status = 'queued' ORDER BY (parent_lease_id IS NULL), id").fetchall():
            root = c.execute("SELECT * FROM roots WHERE root_id = ?", (req["root_id"],)).fetchone()
            if self._past_deadline(root):
                c.execute("UPDATE requests SET status = 'denied', reason = 'root-deadline' WHERE id = ?", (req["id"],))
                self._emit(c, req["root_id"], None, "request-denied", request_id=req["id"], reason="root-deadline")
            elif self._admissible(c, req, root):
                granted.append(self._grant(c, req))
        return granted

    @staticmethod
    def _scopes(req: sqlite3.Row) -> list[str]:
        return sorted({"machine", f"provider:{req['provider']}", *json.loads(req["resources"])})

    def _admissible(self, c: sqlite3.Connection, req: sqlite3.Row, root: sqlite3.Row) -> bool:
        held = c.execute("SELECT COUNT(*) FROM leases WHERE root_id = ? AND holds_slot = 1", (root["root_id"],)).fetchone()[0]
        if req["parent_lease_id"] is None:
            # Reserve capacity for queued children so parents waiting on them cannot starve them.
            kids = c.execute(
                "SELECT COUNT(*) FROM requests WHERE root_id = ? AND status = 'queued' AND parent_lease_id IS NOT NULL",
                (root["root_id"],),
            ).fetchone()[0]
            held += kids
        if held >= root["max_live"]:
            return False
        for scope in self._scopes(req):
            lim = c.execute("SELECT max_live FROM limits WHERE scope = ?", (scope,)).fetchone()
            if lim is not None:
                live = c.execute(
                    "SELECT COUNT(*) FROM lease_resources r JOIN leases l USING (lease_id) WHERE r.resource = ? AND l.holds_slot = 1",
                    (scope,),
                ).fetchone()[0]
                if live >= lim[0]:
                    return False
        return True

    def _grant(self, c: sqlite3.Connection, req: sqlite3.Row) -> Lease:
        now, token = self._now().isoformat(), self._next_token(c)
        lid = c.execute(
            "INSERT INTO leases(request_id, root_id, work_package, role, provider, purpose, depth, parent_lease_id, state,"
            " fencing_token, epoch, holds_slot, created_utc, updated_utc) VALUES (?,?,?,?,?,?,?,?,'reserved',?,?,1,?,?)",
            (req["id"], req["root_id"], req["work_package"], req["role"], req["provider"], req["purpose"], req["depth"],
             req["parent_lease_id"], token, self._epoch(c), now, now),
        ).lastrowid
        c.executemany("INSERT INTO lease_resources(lease_id, resource) VALUES (?, ?)", [(lid, s) for s in self._scopes(req)])
        c.execute("UPDATE requests SET status = 'granted', lease_id = ? WHERE id = ?", (lid, req["id"]))
        self._emit(c, req["root_id"], lid, "granted", request_id=req["id"], role=req["role"], depth=req["depth"], token=token)
        return _lease(self._row(c, lid))

    # ---- lease lifecycle ------------------------------------------------------------------------

    def get_lease(self, lease_id: int) -> Lease:
        return _lease(self._row(self._conn, lease_id))

    def lease_for_request(self, request_id: int) -> Lease | None:
        row = self._conn.execute("SELECT * FROM leases WHERE request_id = ?", (request_id,)).fetchone()
        return _lease(row) if row else None

    def assert_current(self, lease_id: int, token: int) -> None:
        """Call before committing any patch or evidence on behalf of a lease holder."""
        self._fenced(self._row(self._conn, lease_id), token)

    def transition(self, lease_id: int, token: int, new_state: str) -> Lease:
        with self._tx() as c:
            row = self._row(c, lease_id)
            self._fenced(row, token)
            if new_state not in TRANSITIONS.get(row["state"], ()):
                raise InvalidTransition(f"{row['state']} -> {new_state}")
            c.execute("UPDATE leases SET state = ?, updated_utc = ? WHERE lease_id = ?", (new_state, self._now().isoformat(), lease_id))
            self._emit(c, row["root_id"], lease_id, "state", old=row["state"], new=new_state)
            return _lease(self._row(c, lease_id))

    def record_handle(self, lease_id: int, token: int, handle: str) -> Lease:
        """Persist the process or session handle immediately after launch acknowledgment; starting -> running."""
        with self._tx() as c:
            row = self._row(c, lease_id)
            self._fenced(row, token)
            if row["state"] != "starting":
                raise InvalidTransition(f"handle recorded in state {row['state']}")
            if not handle:
                raise ValueError("empty handle")
            c.execute("UPDATE leases SET handle = ?, state = 'running', updated_utc = ? WHERE lease_id = ?", (handle, self._now().isoformat(), lease_id))
            self._emit(c, row["root_id"], lease_id, "handle-recorded")
            return _lease(self._row(c, lease_id))

    def release(self, lease_id: int, token: int, final_state: str, *, termination_confirmed: bool) -> list[Lease]:
        """Free the slot. Only after confirmed termination. Returns the leases promoted from the queue."""
        if final_state not in TERMINAL:
            raise ValueError(f"final_state must be one of {TERMINAL}")
        with self._tx() as c:
            row = self._row(c, lease_id)
            self._fenced(row, token)
            if not row["holds_slot"]:
                raise InvalidTransition("lease already released")
            if not termination_confirmed:
                raise ReleaseDenied("termination not confirmed; reconcile before releasing")
            return self._release(c, row, final_state)

    def _release(self, c: sqlite3.Connection, row: sqlite3.Row, final_state: str) -> list[Lease]:
        c.execute(
            "UPDATE leases SET state = ?, final_state = ?, holds_slot = 0, updated_utc = ? WHERE lease_id = ?",
            (final_state, final_state, self._now().isoformat(), row["lease_id"]),
        )
        self._emit(c, row["root_id"], row["lease_id"], "released", final_state=final_state)
        return self._dispatch(c)

    def takeover(self, lease_id: int, expected_token: int) -> Lease:
        """Compare-and-swap ownership: issue a higher token, fencing the previous holder."""
        with self._tx() as c:
            row = self._row(c, lease_id)
            self._fenced(row, expected_token)
            if not row["holds_slot"]:
                raise InvalidTransition("lease already released")
            c.execute("UPDATE leases SET fencing_token = ?, updated_utc = ? WHERE lease_id = ?", (self._next_token(c), self._now().isoformat(), lease_id))
            self._emit(c, row["root_id"], lease_id, "takeover")
            return _lease(self._row(c, lease_id))

    # ---- recovery -------------------------------------------------------------------------------

    def quarantine_unhandled(self) -> list[int]:
        """After a broker restart: a lease from an older session with no handle may have launched a process.
        Fence its holder and mark it `reconciling`. The slot stays held until resolve_reconciling()."""
        out: list[int] = []
        with self._tx() as c:
            rows = c.execute(
                "SELECT * FROM leases WHERE holds_slot = 1 AND handle IS NULL AND state IN ('reserved', 'starting') AND epoch < ?"
                " ORDER BY lease_id",
                (self._epoch(c),),
            ).fetchall()
            for row in rows:
                c.execute(
                    "UPDATE leases SET state = 'reconciling', fencing_token = ?, updated_utc = ? WHERE lease_id = ?",
                    (self._next_token(c), self._now().isoformat(), row["lease_id"]),
                )
                self._emit(c, row["root_id"], row["lease_id"], "quarantined", old=row["state"])
                out.append(row["lease_id"])
        return out

    def resolve_reconciling(self, lease_id: int, token: int, outcome: str, *, handle: str | None = None) -> Lease:
        """outcome: 'terminated' (confirmed gone, releases as failed), 'alive' (needs the handle) or 'unknown' (operator required)."""
        if outcome not in ("terminated", "alive", "unknown"):
            raise ValueError(f"unknown outcome: {outcome!r}")
        if outcome == "alive" and not handle:
            raise ValueError("alive requires a handle")
        with self._tx() as c:
            row = self._row(c, lease_id)
            self._fenced(row, token)
            if row["state"] != "reconciling":
                raise InvalidTransition(f"resolve in state {row['state']}")
            if outcome == "terminated":
                self._emit(c, row["root_id"], lease_id, "reconciled", outcome=outcome)
                self._release(c, row, "failed")
            elif outcome == "alive":
                c.execute("UPDATE leases SET state = 'running', handle = ?, updated_utc = ? WHERE lease_id = ?", (handle, self._now().isoformat(), lease_id))
                self._emit(c, row["root_id"], lease_id, "reconciled", outcome=outcome)
            else:
                self._emit(c, row["root_id"], lease_id, "operator-required")
            return _lease(self._row(c, lease_id))

    # ---- queries --------------------------------------------------------------------------------

    def held_count(self, root_id: str | None = None) -> int:
        sql, args = ("SELECT COUNT(*) FROM leases WHERE holds_slot = 1", ()) if root_id is None else (
            "SELECT COUNT(*) FROM leases WHERE holds_slot = 1 AND root_id = ?", (root_id,))
        return int(self._conn.execute(sql, args).fetchone()[0])

    def live_leases(self, root_id: str | None = None) -> list[Lease]:
        """Every lease that holds a slot, oldest first."""
        sql, args = ("SELECT * FROM leases WHERE holds_slot = 1 ORDER BY lease_id", ()) if root_id is None else (
            "SELECT * FROM leases WHERE holds_slot = 1 AND root_id = ? ORDER BY lease_id", (root_id,))
        return [_lease(r) for r in self._conn.execute(sql, args)]

    def queued_parent_ids(self, root_id: str) -> list[int]:
        """The parent of each queued child request, in the order the queue will dispatch them."""
        return [r[0] for r in self._conn.execute(
            "SELECT parent_lease_id FROM requests WHERE root_id = ? AND status = 'queued' AND parent_lease_id IS NOT NULL ORDER BY id", (root_id,))]

    def note(self, root_id: str | None, lease_id: int | None, kind: str, **payload: Any) -> None:
        """Append an event on the broker's behalf. Its kinds are namespaced so it cannot forge a store event."""
        if not NOTE_KIND.fullmatch(kind):
            raise ValueError(f"a broker event kind must look like 'broker-some-thing': {kind!r}")
        with self._tx() as c:
            self._emit(c, root_id, lease_id, kind, **payload)

    def queued_count(self, root_id: str) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM requests WHERE status = 'queued' AND root_id = ?", (root_id,)).fetchone()[0])

    def detect_stall(self, root_id: str) -> bool:
        """True when every held slot waits on a dependency and child requests are queued: parents must hand back."""
        c = self._conn
        held = c.execute("SELECT COUNT(*) FROM leases WHERE root_id = ? AND holds_slot = 1", (root_id,)).fetchone()[0]
        waiting = c.execute(
            "SELECT COUNT(*) FROM leases WHERE root_id = ? AND holds_slot = 1 AND state = 'waiting-on-dependency'", (root_id,)
        ).fetchone()[0]
        kids = c.execute(
            "SELECT COUNT(*) FROM requests WHERE root_id = ? AND status = 'queued' AND parent_lease_id IS NOT NULL", (root_id,)
        ).fetchone()[0]
        return held > 0 and waiting == held and kids > 0

    @staticmethod
    def _event(r: sqlite3.Row) -> dict[str, Any]:
        return {"seq": r["seq"], "ts": r["ts_utc"], "root_id": r["root_id"], "lease_id": r["lease_id"], "kind": r["kind"],
                "payload": json.loads(r["payload"])}

    def events(self, root_id: str | None = None) -> list[dict[str, Any]]:
        sql, args = ("SELECT * FROM events ORDER BY seq", ()) if root_id is None else (
            "SELECT * FROM events WHERE root_id = ? ORDER BY seq", (root_id,))
        return [self._event(r) for r in self._conn.execute(sql, args)]

    def lease_events(self, lease_id: int) -> list[dict[str, Any]]:
        """The events of one lease, in order."""
        return [self._event(r) for r in self._conn.execute("SELECT * FROM events WHERE lease_id = ? ORDER BY seq", (lease_id,))]

    def root_deadline(self, root_id: str) -> datetime | None:
        """The root task's UTC deadline, or None when it has none."""
        row = self._conn.execute("SELECT deadline_utc FROM roots WHERE root_id = ?", (root_id,)).fetchone()
        if row is None:
            raise KeyError(root_id)
        return datetime.fromisoformat(row["deadline_utc"]) if row["deadline_utc"] else None
