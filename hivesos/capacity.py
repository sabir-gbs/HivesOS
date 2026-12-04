# SPDX-License-Identifier: AGPL-3.0-or-later
"""Capacity policy for an unknown quota and for audit headroom: HIVESOS.md section 5 (quota and headroom) and runtime eval RT-19.

Two rules, both fail closed:
- While a provider's quota is unknown (it always is until an adapter exposes a usage signal), at most `unknown_quota_cap` leases run on it at a
  time and the rest queue: the "conservative waves" of section 5. A provider reported unavailable takes no launch at all.
- Before a work launch, audit and verification headroom must remain: the providers of the mandatory audit roles must be usable, and the root
  must keep `audit_headroom` minutes after the launch's own hard budget. Otherwise the launch is blocked and the blocker is reported. Audit
  and verification roles are never blocked by headroom, and no role is ever routed to another provider (section 4.2 item 3).

The specification gives no numbers for either, so the policy has none by default: the owner sets them. For the headroom, the specification's
own budget table gives hard budgets of 90 minutes for the Opus auditor, 180 for the Sol auditor and 240 for the Astra judge.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from hivesos.budget import _policy, _roles
from hivesos.store import HARD_CEILING

AUDIT_ROLES = ("opus-auditor", "sol-auditor", "astra-judge")  # the primary auditors and the default technical judge, spec section 7.1 steps 2 and 3
AUDIT_CLASSES = ("auditor_judge", "escalation")  # the timeout policy's own classes for audit and judge roles
VERIFICATION_ROLES = ("eval-executor", "eval-verifier", "content-eval-verifier", "numerical-verifier")  # roles that run or reproduce evals and figures


def is_work_role(role_id: str) -> bool:
    """False for the roles that audit, judge or verify, which headroom exists to protect. KeyError for a role the registry does not have."""
    return _policy()["role_class"][role_id] not in AUDIT_CLASSES and role_id not in VERIFICATION_ROLES


@dataclass(frozen=True)
class CapacityPolicy:
    unknown_quota_cap: int  # live leases per provider while its quota is unknown
    audit_headroom: Fraction  # minutes the root must keep after a work launch's own hard budget
    audit_roles: tuple[str, ...] = AUDIT_ROLES  # the roles whose providers must stay usable for a work launch to go

    def __post_init__(self) -> None:
        cap = self.unknown_quota_cap
        if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= HARD_CEILING:
            raise ValueError(f"unknown_quota_cap must be an integer from 1 to {HARD_CEILING}")
        room = self.audit_headroom
        if isinstance(room, bool) or not isinstance(room, (int, Fraction)) or room < 0:
            raise ValueError("audit_headroom must be a non-negative whole number or Fraction of minutes")
        object.__setattr__(self, "audit_headroom", Fraction(room))
        roles = self.audit_roles
        if not isinstance(roles, tuple) or not roles or len(set(roles)) != len(roles) or not all(r in _roles() for r in roles):
            raise ValueError("audit_roles must be a non-empty tuple of distinct role ids from the registry")
