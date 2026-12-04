# SPDX-License-Identifier: AGPL-3.0-or-later
"""Capacity policy: the owner's numbers for an unknown quota and for audit headroom. HIVESOS.md section 5 (quota and headroom) and RT-19.

The specification gives no numbers for either, so the policy has none by default. Which roles are work and which are audit or verification
is read from the registry and the timeout policy, not from a list kept here.
"""
import unittest
from fractions import Fraction

from hivesos.capacity import AUDIT_ROLES, CapacityPolicy, is_work_role


class PolicyTests(unittest.TestCase):
    def test_the_numbers_have_no_defaults(self) -> None:
        with self.assertRaises(TypeError):
            CapacityPolicy()  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            CapacityPolicy(unknown_quota_cap=2)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            CapacityPolicy(audit_headroom=10)  # type: ignore[call-arg]

    def test_the_audit_roles_default_to_the_ones_the_audit_lifecycle_names(self) -> None:
        p = CapacityPolicy(unknown_quota_cap=2, audit_headroom=10)
        self.assertEqual((p.audit_roles, AUDIT_ROLES), (("opus-auditor", "sol-auditor", "astra-judge"),) * 2)

    def test_whole_numbers_are_kept_as_exact_fractions(self) -> None:
        p = CapacityPolicy(unknown_quota_cap=2, audit_headroom=10)
        self.assertEqual((p.audit_headroom, type(p.audit_headroom), p.unknown_quota_cap), (Fraction(10), Fraction, 2))
        self.assertEqual(CapacityPolicy(unknown_quota_cap=1, audit_headroom=Fraction(5, 2)).audit_headroom, Fraction(5, 2))
        self.assertEqual(CapacityPolicy(unknown_quota_cap=1, audit_headroom=0).audit_headroom, Fraction(0))

    def test_bad_values_are_refused(self) -> None:
        good = dict(unknown_quota_cap=2, audit_headroom=10)
        bad = [
            dict(unknown_quota_cap=0), dict(unknown_quota_cap=-1), dict(unknown_quota_cap=13), dict(unknown_quota_cap=True),
            dict(unknown_quota_cap=2.0), dict(unknown_quota_cap="2"),
            dict(audit_headroom=-1), dict(audit_headroom=1.5), dict(audit_headroom="10"), dict(audit_headroom=True),
            dict(audit_roles=()), dict(audit_roles=["opus-auditor"]), dict(audit_roles=("no-such-role",)), dict(audit_roles=("opus-auditor", "opus-auditor")),
            dict(audit_roles="opus-auditor"),
        ]
        for kw in bad:
            with self.subTest(kw), self.assertRaises(ValueError):
                CapacityPolicy(**{**good, **kw})  # type: ignore[arg-type]

    def test_the_largest_cap_is_the_spec_ceiling(self) -> None:
        self.assertEqual(CapacityPolicy(unknown_quota_cap=12, audit_headroom=0).unknown_quota_cap, 12)


class WorkRoleTests(unittest.TestCase):
    def test_audit_judge_and_escalation_roles_are_not_work(self) -> None:
        for role in ("opus-auditor", "sol-auditor", "security-auditor", "astra-judge", "fable-judge", "release-judge", "technical-escalation-judge", "strategic-escalation-judge"):
            self.assertFalse(is_work_role(role), role)

    def test_verification_roles_are_not_work(self) -> None:
        for role in ("eval-executor", "eval-verifier", "content-eval-verifier", "numerical-verifier"):
            self.assertFalse(is_work_role(role), role)

    def test_every_other_role_is_work(self) -> None:
        for role in ("general-worker", "complex-worker", "planner", "researcher", "content-writer", "unit-test-worker", "main-orchestrator", "computer-use-worker"):
            self.assertTrue(is_work_role(role), role)

    def test_an_unknown_role_is_refused(self) -> None:
        with self.assertRaises(KeyError):
            is_work_role("no-such-role")


if __name__ == "__main__":
    unittest.main()
