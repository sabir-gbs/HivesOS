# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lease store demo. Runs today with no model calls: python3 -m examples.lease_demo

Shows the mechanics the HivesOS broker is built on: a hard cap with a queue, fencing tokens that lock out
a stale holder, and slots that are only freed after confirmed termination.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from hivesos.store import ReleaseDenied, StaleFence, Store


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "state.db")
        store.create_root("demo", max_live=3)

        outcomes = [
            store.acquire("demo", work_package=f"wp{i}", attempt=1, invocation_id=f"inv{i}", role="general-worker")
            for i in range(5)
        ]
        print("requested 5 launches against a cap of 3:", [o.status for o in outcomes])

        first = outcomes[0].lease
        assert first is not None
        try:
            store.release(first.lease_id, first.fencing_token, "failed", termination_confirmed=False)
        except ReleaseDenied:
            print("release without confirmed termination: refused, slot still held")

        promoted = store.release(first.lease_id, first.fencing_token, "completed", termination_confirmed=True)
        print("released wp0 after confirmed termination; promoted from queue:", [p.work_package for p in promoted])

        second = outcomes[1].lease
        assert second is not None
        newer = store.takeover(second.lease_id, second.fencing_token)
        try:
            store.transition(second.lease_id, second.fencing_token, "starting")
        except StaleFence:
            print(f"stale holder (token {second.fencing_token}) rejected after takeover to token {newer.fencing_token}")

        print("live slots:", store.held_count("demo"), "| events logged:", len(store.events("demo")))
        store.close()


if __name__ == "__main__":
    main()
