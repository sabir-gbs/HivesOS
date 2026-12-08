# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared helpers for the conformance fixtures: hashes, the repository root and a small three-round ledger."""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Mapping

from hivesos.rounds import Ledger, Plan

ROOT = Path(__file__).resolve().parent.parent
RUBRIC = tuple(f"crit-{n}" for n in range(1, 11))
TENS = {name: 10 for name in RUBRIC}
WHEN = "2026-12-05T09:00:00Z"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stub_env() -> dict[str, str]:
    """The environment a fixture's child process gets: nothing of the caller's but what Windows needs to start Python."""
    return {"SYSTEMROOT": os.environ["SYSTEMROOT"]} if sys.platform == "win32" else {}


SNAPSHOTS = {n: sha(f"conformance snapshot {n}".encode()) for n in (1, 2, 3)}
MANIFESTS = {n: sha(f"conformance manifest {n}".encode()) for n in (1, 2, 3)}


def three_round_ledger(results: Mapping[str, str] | None = None, *, findings: bool = True, close: bool = True, ledger_class: type[Ledger] = Ledger) -> Ledger:
    """Three rounds, each with one finding and one baseline eval, every eval passed on its round's snapshot. `results` then sets the status of an eval on the
    final snapshot after the rounds closed (a later failure or a result that is not a pass), or `none` leaves an eval with no result so its round cannot close."""
    results = results or {}
    ledger = ledger_class("root-1")
    for n in (1, 2, 3):
        plan = Plan(n, SNAPSHOTS[n], RUBRIC, {f"F-{n}": (f"ev-{n}",)} if findings else {}, (f"base-{n}",))
        assert ledger.open_round(plan) == []
        wanted = ledger.inherited(n) | ({f"ev-{n}", f"base-{n}"} if findings else {f"base-{n}"})
        for eval_id in sorted(wanted):
            if results.get(eval_id) != "none":
                ledger.record(eval_id, SNAPSHOTS[n], "passed")
        if close:
            ledger.close(n, scores=TENS, reported_total=100, judge_verdict=f"jv-{n}")
    for eval_id, status in sorted(results.items()):
        if status != "none":
            ledger.record(eval_id, SNAPSHOTS[3], status)
    return ledger
