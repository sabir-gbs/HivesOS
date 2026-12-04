# SPDX-License-Identifier: AGPL-3.0-or-later
"""Conformance fixtures for the runtime acceptance evals RT-01 to RT-27 of HIVESOS.md section 13.

`python3 -m conformance` runs every registered fixture on fakes and reports `FAKE_PASS`, `FAIL` or `NOT_RUN` for each eval. Nothing here calls a live
provider, so no result is ever `LIVE_PASS`. A later Rust version reads the same state and files and must pass the same scenarios.
"""
from __future__ import annotations

from conformance.runner import Fixture, Impl, Result, Run, execute, variant

EVAL_IDS = tuple(f"RT-{n:02d}" for n in range(1, 28))

__all__ = ["EVAL_IDS", "Fixture", "Impl", "Result", "Run", "execute", "fixtures", "variant"]


def fixtures() -> dict[str, Fixture]:
    """Every registered fixture by eval id."""
    from conformance import audit, content, evidence, models, platform, runtime, safety

    found: dict[str, Fixture] = {}
    for group in (audit.FIXTURES, content.FIXTURES, evidence.FIXTURES, models.FIXTURES, platform.FIXTURES, runtime.FIXTURES, safety.FIXTURES):
        for fixture in group:
            assert fixture.eval_id in EVAL_IDS and fixture.eval_id not in found, fixture.eval_id
            found[fixture.eval_id] = fixture
    return found
