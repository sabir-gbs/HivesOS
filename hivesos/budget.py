# SPDX-License-Identifier: AGPL-3.0-or-later
"""Effective timeout budgets, HIVESOS.md section 6. Exact arithmetic in minutes (Fraction).

effective_hard = min(role hard, remaining root time, other authorized limit)
effective_soft = min(role soft, effective_hard). Idle inspection is never multiplied.
A role override replaces profile x multiplier and is not multiplied again.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

from hivesos.registry import Role, load_roles

POLICY_PATH = Path(__file__).resolve().parent.parent / "policies" / "timeouts.json"


class LaunchBlocked(Exception):
    """No time is left to run the role: report blocked, never a fake pass."""


@dataclass(frozen=True)
class Budget:
    soft: Fraction
    idle: Fraction
    hard: Fraction


@cache
def _policy() -> dict[str, Any]:
    return json.loads(POLICY_PATH.read_text(encoding="utf-8"))


@cache
def _roles() -> dict[str, Role]:
    return {r.id: r for r in load_roles()}


def effective_budget(role_id: str, remaining_root: Fraction, other_limit: Fraction | None = None) -> Budget:
    p, role = _policy(), _roles()[role_id]
    prof = p["profiles"][f"{role.family} {role.effort}"]
    ov = p["overrides"].get(role_id)
    if ov:
        soft, hard = Fraction(ov["soft"]), Fraction(ov["hard"])
    else:
        m = Fraction(p["multipliers"][p["role_class"][role_id]])
        soft, hard = prof["soft"] * m, prof["hard"] * m
    limits = [hard, max(Fraction(0), Fraction(remaining_root))]
    if other_limit is not None:
        limits.append(Fraction(other_limit))
    eff_hard = min(limits)
    if eff_hard <= 0:
        raise LaunchBlocked(f"{role_id}: no authorized time remains")
    return Budget(min(soft, eff_hard), min(Fraction(prof["idle"]), eff_hard), eff_hard)
