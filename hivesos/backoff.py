# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded backoff for a rate-limited provider: HIVESOS.md sections 4.2 item 3 and 6, runtime eval RT-08.

A rate limit is waited out, never routed to an API (section 4.2). The wait is bounded three ways: it doubles from the owner's base
up to the owner's cap, the policy allows only a set number of waits for one work package, and no wait may use up the time left in
the root budget. A time the provider itself gives is never undercut, and may pass the cap, because it is the provider's word.

The specification gives no backoff numbers, so `BackoffPolicy` has no defaults. The owner sets base, cap and the number of waits.
All amounts are exact minutes (Fraction), never floats.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction


class BackoffExhausted(Exception):
    """The policy allows no more waits for this work package: stop and report, do not retry."""


class NoTimeToWait(Exception):
    """The wait would use up the whole root budget: report blocked, not a fake pass."""


def _minutes(value: object, name: str, *, positive: bool = False) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)) or value < 0 or (positive and value == 0):
        raise ValueError(f"{name} must be a {'positive' if positive else 'non-negative'} whole number or Fraction of minutes")
    return Fraction(value)


def _count(value: object, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


@dataclass(frozen=True)
class BackoffPolicy:
    base: Fraction  # minutes before the first retry
    cap: Fraction  # the longest wait this policy computes by itself
    max_waits: int  # how many rate-limit waits one work package may take

    def __post_init__(self) -> None:
        object.__setattr__(self, "base", _minutes(self.base, "base", positive=True))
        object.__setattr__(self, "cap", _minutes(self.cap, "cap"))  # not below a positive base, so positive
        _count(self.max_waits, "max_waits", minimum=1)
        if self.cap < self.base:
            raise ValueError("cap must not be below base")


def retry_delay(policy: BackoffPolicy, waits_done: int, *, provider_wait: Fraction | int | None, remaining_root: Fraction | int | None) -> Fraction:
    """Minutes to wait before the next try. waits_done counts the waits already taken for this work package. provider_wait is the time the
    provider asked for, if it said. remaining_root is the time left in the root budget, or None when the root has no deadline."""
    if not isinstance(policy, BackoffPolicy):
        raise ValueError("policy must be a BackoffPolicy")
    waits = _count(waits_done, "waits_done", minimum=0)
    asked = Fraction(0) if provider_wait is None else _minutes(provider_wait, "provider_wait")
    left = None if remaining_root is None else _minutes(remaining_root, "remaining_root")
    if waits >= policy.max_waits:
        raise BackoffExhausted(f"{waits} waits taken, the policy allows {policy.max_waits}")
    delay = max(min(policy.cap, policy.base * 2**waits), asked)  # the provider's time is never undercut, and may pass the cap
    if left is not None and delay >= left:
        raise NoTimeToWait("the wait would use the whole time left in the root budget")
    return delay
