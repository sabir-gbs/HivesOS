# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded backoff for a rate-limited provider. HIVESOS.md sections 4.2 item 3 and 6, runtime eval RT-08.

The specification gives no backoff numbers, so the policy has no defaults: the owner sets them. The tests use small numbers written out here.
"""
import unittest
from fractions import Fraction

from hivesos.backoff import BackoffExhausted, BackoffPolicy, NoTimeToWait, retry_delay

F = Fraction


class PolicyTests(unittest.TestCase):
    def test_there_are_no_defaults(self) -> None:
        with self.assertRaises(TypeError):
            BackoffPolicy()  # type: ignore[call-arg]

    def test_whole_numbers_are_kept_as_exact_fractions(self) -> None:
        p = BackoffPolicy(base=1, cap=Fraction(7, 2), max_waits=3)
        self.assertEqual((p.base, p.cap, type(p.base), type(p.cap)), (F(1), F(7, 2), Fraction, Fraction))

    def test_bad_values_are_refused(self) -> None:
        bad = [
            dict(base=0, cap=4, max_waits=3),  # a zero wait is no backoff
            dict(base=-1, cap=4, max_waits=3),
            dict(base=1.5, cap=4, max_waits=3),
            dict(base="1", cap=4, max_waits=3),
            dict(base=True, cap=4, max_waits=3),
            dict(base=2, cap=1, max_waits=3),  # the cap is below the base
            dict(base=1, cap=4.0, max_waits=3),
            dict(base=1, cap=4, max_waits=0),
            dict(base=1, cap=4, max_waits=-1),
            dict(base=1, cap=4, max_waits=2.0),
            dict(base=1, cap=4, max_waits=True),
        ]
        for kw in bad:
            with self.subTest(kw), self.assertRaises(ValueError):
                BackoffPolicy(**kw)  # type: ignore[arg-type]

    def test_a_cap_equal_to_the_base_is_allowed(self) -> None:
        self.assertEqual(BackoffPolicy(base=2, cap=2, max_waits=1).cap, F(2))


class DelayTests(unittest.TestCase):
    policy = BackoffPolicy(base=1, cap=8, max_waits=6)

    def delay(self, waits: int, **kw):  # type: ignore[no-untyped-def]
        return retry_delay(self.policy, waits, provider_wait=kw.get("provider_wait"), remaining_root=kw.get("remaining_root"))

    def test_the_wait_doubles_each_time_and_stops_growing_at_the_cap(self) -> None:
        self.assertEqual([self.delay(n) for n in range(6)], [F(1), F(2), F(4), F(8), F(8), F(8)])

    def test_the_wait_is_exact_for_fractions(self) -> None:
        p = BackoffPolicy(base=F(1, 3), cap=F(5, 3), max_waits=4)
        self.assertEqual([retry_delay(p, n, provider_wait=None, remaining_root=None) for n in range(4)], [F(1, 3), F(2, 3), F(4, 3), F(5, 3)])

    def test_the_policy_allows_only_max_waits_waits(self) -> None:
        with self.assertRaises(BackoffExhausted):
            self.delay(6)
        with self.assertRaises(BackoffExhausted):
            self.delay(7)

    def test_the_provider_time_is_never_undercut_and_may_pass_the_cap(self) -> None:
        self.assertEqual(self.delay(0, provider_wait=F(3)), F(3))  # later than our own first wait
        self.assertEqual(self.delay(3, provider_wait=F(3)), F(8))  # earlier than our own wait: ours stands
        self.assertEqual(self.delay(3, provider_wait=F(20)), F(20))  # the provider's word beats our cap
        self.assertEqual(self.delay(0, provider_wait=F(0)), F(1))

    def test_no_wait_may_use_up_the_whole_root_budget(self) -> None:
        self.assertEqual(self.delay(2, remaining_root=F(5)), F(4))
        with self.assertRaises(NoTimeToWait):
            self.delay(2, remaining_root=F(4))  # waiting exactly the time left leaves none to run
        with self.assertRaises(NoTimeToWait):
            self.delay(2, remaining_root=F(3))
        with self.assertRaises(NoTimeToWait):
            self.delay(0, provider_wait=F(9), remaining_root=F(9))

    def test_a_root_with_no_deadline_never_runs_out_of_time(self) -> None:
        self.assertEqual(self.delay(5, remaining_root=None), F(8))

    def test_exhaustion_is_reported_before_the_time_check(self) -> None:
        with self.assertRaises(BackoffExhausted):
            self.delay(6, remaining_root=F(1))

    def test_bad_arguments_are_refused(self) -> None:
        for waits in (-1, 1.5, True, "1", None):
            with self.subTest(waits), self.assertRaises(ValueError):
                retry_delay(self.policy, waits, provider_wait=None, remaining_root=None)  # type: ignore[arg-type]
        for bad in (F(-1), 1.5, "1", True):
            with self.subTest(bad), self.assertRaises(ValueError):
                retry_delay(self.policy, 0, provider_wait=bad, remaining_root=None)  # type: ignore[arg-type]
            with self.subTest(bad), self.assertRaises(ValueError):
                retry_delay(self.policy, 0, provider_wait=None, remaining_root=bad)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            retry_delay("policy", 0, provider_wait=None, remaining_root=None)  # type: ignore[arg-type]

    def test_whole_numbers_are_accepted_as_minutes(self) -> None:
        self.assertEqual(retry_delay(self.policy, 0, provider_wait=2, remaining_root=10), F(2))


if __name__ == "__main__":
    unittest.main()
