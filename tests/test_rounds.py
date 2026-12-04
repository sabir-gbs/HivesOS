# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scoring computed in code and the strict round barrier: HIVESOS.md sections 7.1 and 8.1, runtime eval RT-12 on fixtures."""
import unittest

from hivesos.rounds import Ledger, Plan, Reopening, check_total, total
from tests.records import sha

S1, S2, S3, S4 = (sha(f"snapshot {n}".encode()) for n in (1, 2, 3, 4))
RUBRIC = tuple(f"crit-{n}" for n in range(1, 11))
TENS = {c: 10 for c in RUBRIC}


def scores(**over: int) -> dict[str, int]:
    return {**TENS, **{k.replace("_", "-"): v for k, v in over.items()}}


def plan(number: int = 1, snapshot: str = S1, findings=None, baseline=("base-1",), rubric=RUBRIC) -> Plan:  # type: ignore[no-untyped-def]
    return Plan(number, snapshot, rubric, {"F-1": ("ev-1",)} if findings is None else findings, baseline)


class ScoreTests(unittest.TestCase):
    def test_the_total_is_the_sum_of_ten_scores(self) -> None:
        self.assertEqual(total(TENS), 100)
        self.assertEqual(total(scores(crit_1=0, crit_2=7, crit_10=3)), 100 - 10 - 3 - 7)
        self.assertEqual(total({c: 0 for c in RUBRIC}), 0)

    def test_exactly_ten_scores_each_a_whole_number_from_zero_to_ten(self) -> None:
        bad = [
            {c: 10 for c in RUBRIC[:9]},
            {**TENS, "crit-11": 10},
            scores(crit_1=11),
            scores(crit_1=-1),
            scores(crit_1=7.5),
            scores(crit_1=True),
            scores(crit_1="10"),
            scores(crit_1=None),
            {},
            "scores",
            None,
            {1: 10, **{c: 10 for c in RUBRIC[1:]}},
        ]
        for case in bad:
            with self.subTest(case), self.assertRaises(ValueError):
                total(case)  # type: ignore[arg-type]

    def test_the_criteria_must_be_the_ones_the_rubric_locked(self) -> None:
        other = {f"other-{n}": 10 for n in range(1, 11)}
        self.assertEqual(check_total(other, 100, rubric=RUBRIC), ["scores-invalid"])
        self.assertEqual(check_total(TENS, 100, rubric=RUBRIC), [])

    def test_a_reported_total_that_differs_from_the_scores_is_rejected(self) -> None:
        self.assertEqual(check_total(TENS, 100), [])
        self.assertEqual(check_total(scores(crit_1=9), 100), ["total-mismatch"])
        self.assertEqual(check_total(scores(crit_1=9), 99), [])
        for reported in (100.0, 99.0, "100", None, True, 101, -1):
            with self.subTest(reported):
                self.assertEqual(check_total(TENS, reported), ["total-mismatch"])
        one = {**{c: 0 for c in RUBRIC}, "crit-1": 1}
        self.assertEqual(check_total(one, 1), [])
        self.assertEqual(check_total(one, True), ["total-mismatch"])  # True == 1, and still no total

    def test_invalid_scores_are_reported_not_raised(self) -> None:
        self.assertEqual(check_total({}, 100), ["scores-invalid"])
        self.assertEqual(check_total(scores(crit_1=11), 110), ["scores-invalid"])


class PlanTests(unittest.TestCase):
    def test_a_valid_plan_is_frozen(self) -> None:
        p = plan()
        with self.assertRaises(TypeError):
            p.findings["F-2"] = ("ev-2",)  # type: ignore[index]
        self.assertEqual((p.number, p.snapshot, p.baseline), (1, S1, ("base-1",)))

    def test_bad_plans_are_refused(self) -> None:
        bad = [
            dict(number=0), dict(number=4), dict(number=True), dict(number="1"),
            dict(snapshot="abc"), dict(snapshot=S1.upper()),
            dict(rubric=RUBRIC[:9]), dict(rubric=RUBRIC + ("crit-11",)), dict(rubric=("crit-1",) * 10), dict(rubric=tuple(f"bad id {n}" for n in range(10))),
            dict(findings={"F-1": ()}), dict(findings={"F-1": ("ev-1", "ev-1")}), dict(findings={"bad id": ("ev-1",)}), dict(findings={"F-1": ("bad id",)}),
            dict(findings={"F-1": "ev-1"}), dict(findings={"F-1": (5,)}), dict(findings={"F-1": "abc"}), dict(findings={"F-1": {"ev-1"}}), dict(findings={"F-1": 5}),
            dict(findings=["F-1"]),
            dict(baseline=("base-1", "base-1")), dict(baseline=("bad id",)), dict(baseline="base-1"), dict(baseline="abc"), dict(baseline=5), dict(baseline={"base-1"}),
        ]
        for over in bad:
            with self.subTest(over), self.assertRaises(ValueError):
                plan(**over)  # type: ignore[arg-type]

    def test_findings_must_be_a_mapping(self) -> None:
        with self.assertRaises(ValueError):
            Plan(1, S1, RUBRIC, None, ())  # type: ignore[arg-type]

    def test_lists_are_kept_as_tuples(self) -> None:
        p = Plan(1, S1, list(RUBRIC), {"F-1": ["ev-1"]}, ["base-1"])  # type: ignore[arg-type]
        self.assertEqual((p.rubric, p.baseline, p.findings["F-1"]), (RUBRIC, ("base-1",), ("ev-1",)))

    def test_an_eval_cannot_serve_as_both_a_finding_eval_and_a_baseline(self) -> None:
        with self.assertRaises(ValueError):
            plan(findings={"F-1": ("base-1",)})


class Barrier(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = Ledger("root-1")

    def pass_all(self, snapshot: str, *eval_ids: str) -> None:
        for e in eval_ids:
            self.ledger.record(e, snapshot, "passed")

    def close(self, number: int, **kw):  # type: ignore[no-untyped-def]
        args = dict(scores=TENS, reported_total=100, judge_verdict="jv-1")
        args.update(kw)
        return self.ledger.close(number, **args)

    def run_round(self, number: int, snapshot: str, findings, baseline=("base-1",)) -> None:  # type: ignore[no-untyped-def]
        self.assertEqual(self.ledger.open_round(plan(number, snapshot, findings, baseline)), [])
        evals = {e for ids in findings.values() for e in ids} | set(baseline) | self.ledger.inherited(number)
        self.pass_all(snapshot, *sorted(evals))
        self.assertEqual(self.close(number), [])


class OpenTests(Barrier):
    def test_round_one_opens_and_a_round_cannot_open_twice(self) -> None:
        self.assertEqual(self.ledger.open_round(plan(1)), [])
        self.assertEqual(self.ledger.open_round(plan(1)), ["round-exists"])

    def test_a_later_round_cannot_open_until_the_one_before_is_closed(self) -> None:
        self.assertEqual(self.ledger.open_round(plan(2, S2)), ["previous-round-open"])  # round 1 does not exist
        self.ledger.open_round(plan(1))
        self.assertEqual(self.ledger.open_round(plan(2, S2)), ["previous-round-open"])  # round 1 is not closed
        self.assertEqual(self.ledger.open_round(plan(3, S3)), ["previous-round-open"])

    def test_round_three_waits_for_round_two_and_not_only_for_round_one(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",)))  # round 1 is closed, round 2 is open
        self.assertEqual(self.ledger.open_round(plan(3, S3, {"F-3": ("ev-3",)}, baseline=("base-3",))), ["previous-round-open"])

    def test_the_rubric_is_locked_for_all_three_rounds(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, rubric=tuple(reversed(RUBRIC)))), ["rubric-changed"])  # fail closed on a reorder
        changed = tuple(f"alt-{n}" for n in range(1, 11))
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, rubric=changed)), ["rubric-changed"])
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)})), [])

    def test_an_eval_id_cannot_be_reused_for_another_purpose_in_a_later_round(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("ev-1",)})), ["eval-reused:ev-1"])

    def test_a_reused_eval_is_listed_once_even_when_two_findings_name_it(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        got = self.ledger.open_round(plan(2, S2, {"F-2": ("ev-1",), "F-3": ("ev-1",)}, baseline=("base-2",)))
        self.assertEqual(got, ["eval-reused:ev-1"])

    def test_a_finding_eval_cannot_be_an_eval_an_earlier_round_used_as_a_baseline(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("base-1",)}, baseline=("base-2",))), ["eval-reused:base-1"])

    def test_every_reason_for_refusing_a_round_is_listed_once_in_order(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        got = self.ledger.open_round(plan(2, S2, {"F-1": ("ev-1", "base-1")}, baseline=("base-2",), rubric=tuple(reversed(RUBRIC))))
        self.assertEqual(got, ["duplicate-finding:F-1", "eval-reused:base-1", "eval-reused:ev-1", "rubric-changed"])

    def test_a_finding_id_cannot_be_reused_in_a_later_round(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-1": ("ev-2",)})), ["duplicate-finding:F-1"])

    def test_a_baseline_eval_may_be_listed_again_but_never_a_finding_eval_as_a_baseline(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.assertEqual(self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-1",))), [])  # the same baseline again is the same eval
        other = Ledger("root-8")
        other.open_round(plan(1))
        other.record("ev-1", S1, "passed")
        other.record("base-1", S1, "passed")
        other.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1")
        self.assertEqual(other.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("ev-1",))), ["eval-reused:ev-1"])

    def test_a_round_with_no_findings_may_keep_the_snapshot_because_nothing_was_changed(self) -> None:
        self.run_round(1, S1, {})
        self.assertEqual(self.ledger.open_round(plan(2, S1, {})), [])

    def test_a_ledger_needs_a_valid_root_id(self) -> None:
        for bad in ("", "bad id", None, 5):
            with self.subTest(bad), self.assertRaises(ValueError):
                Ledger(bad)  # type: ignore[arg-type]

    def test_a_round_that_is_not_a_plan_is_refused(self) -> None:
        with self.assertRaises(TypeError):
            self.ledger.open_round({"number": 1})  # type: ignore[arg-type]


class CloseTests(Barrier):
    def setUp(self) -> None:
        super().setUp()
        self.ledger.open_round(plan())

    def test_a_round_closes_when_every_required_eval_passed_on_its_snapshot_and_the_judge_agrees(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.assertEqual(self.close(1), [])
        self.assertTrue(self.ledger.closed(1))

    def test_a_missing_eval_blocks_closure(self) -> None:
        self.pass_all(S1, "base-1")
        self.assertEqual(self.close(1), ["eval-missing:ev-1"])
        self.assertFalse(self.ledger.closed(1))

    def test_each_status_is_named_and_only_passed_counts(self) -> None:
        for status in ("failed", "unverified", "blocked"):
            with self.subTest(status):
                ledger = Ledger("root-1")
                ledger.open_round(plan())
                ledger.record("base-1", S1, "passed")
                ledger.record("ev-1", S1, status)
                self.assertEqual(ledger.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1"), [f"eval-{status}:ev-1"])

    def test_a_pass_on_another_snapshot_is_stale(self) -> None:
        self.pass_all(S1, "base-1")
        self.ledger.record("ev-1", S2, "passed")
        self.assertEqual(self.close(1), ["eval-stale:ev-1"])

    def test_a_later_result_on_the_same_snapshot_replaces_an_earlier_one(self) -> None:
        self.pass_all(S1, "base-1")
        self.ledger.record("ev-1", S1, "passed")
        self.ledger.record("ev-1", S1, "failed")
        self.assertEqual(self.close(1), ["eval-failed:ev-1"])
        self.ledger.record("ev-1", S1, "passed")
        self.assertEqual(self.close(1), [])

    def test_the_judge_must_agree(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        for verdict in (None, "", "bad id"):
            with self.subTest(verdict):
                self.assertEqual(self.close(1, judge_verdict=verdict), ["no-judge-approval"])
        self.assertFalse(self.ledger.closed(1))

    def test_the_scores_must_be_valid_and_their_total_must_match(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.assertEqual(self.close(1, scores=scores(crit_1=9), reported_total=100), ["total-mismatch"])
        self.assertEqual(self.close(1, scores={}), ["scores-invalid"])
        self.assertEqual(self.close(1, scores={f"other-{n}": 10 for n in range(1, 11)}), ["scores-invalid"])

    def test_every_reason_is_listed_once_and_sorted(self) -> None:
        got = self.close(1, scores=scores(crit_1=9), judge_verdict=None)
        self.assertEqual(got, sorted(set(got)))
        self.assertEqual(got, ["eval-missing:base-1", "eval-missing:ev-1", "no-judge-approval", "total-mismatch"])

    def test_a_round_that_is_closed_cannot_be_closed_again_or_changed(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.assertEqual(self.close(1), ["round-closed"])
        self.assertEqual(self.ledger.add_finding(1, "F-9", ("ev-9",)), ["round-closed"])

    def test_a_round_that_was_never_opened_cannot_be_closed(self) -> None:
        self.assertEqual(self.close(2), ["round-not-open"])

    def test_a_round_closes_with_less_than_a_perfect_score_in_rounds_one_and_two(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.assertEqual(self.close(1, scores=scores(crit_1=7), reported_total=97), [])

    def test_an_eval_inherited_from_an_earlier_round_is_a_denominator_too(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.ledger.open_round(plan(2, S2, {}, baseline=()))  # nothing new in round 2, but round 1's evals must stay green
        self.pass_all(S2, "ev-1", "base-1")
        self.assertEqual(self.close(2), [])

    def test_a_round_two_may_close_below_a_perfect_score(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",)))
        self.pass_all(S2, "ev-1", "base-1", "ev-2", "base-2")
        self.assertEqual(self.close(2, scores=scores(crit_1=7), reported_total=97), [])

    def test_a_zero_mandatory_eval_denominator_is_unverified_not_a_pass(self) -> None:
        ledger = Ledger("root-2")
        ledger.open_round(plan(findings={}, baseline=()))
        self.assertEqual(ledger.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1"), ["no-mandatory-evals"])

    def test_zero_findings_with_green_baseline_evals_can_close(self) -> None:
        ledger = Ledger("root-2")
        ledger.open_round(plan(findings={}, baseline=("base-1",)))
        ledger.record("base-1", S1, "passed")
        self.assertEqual(ledger.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1"), [])

    def test_a_finding_can_be_added_to_the_open_round_and_then_must_pass(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.assertEqual(self.ledger.add_finding(1, "F-2", ("ev-2",)), [])  # a new regression found during the round
        self.assertEqual(self.close(1), ["eval-missing:ev-2"])
        self.ledger.record("ev-2", S1, "passed")
        self.assertEqual(self.close(1), [])

    def test_a_finding_id_used_by_an_earlier_round_cannot_be_added_to_a_later_one(self) -> None:
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",)))
        self.assertEqual(self.ledger.add_finding(2, "F-1", ("ev-9",)), ["duplicate-finding:F-1"])

    def test_a_finding_needs_valid_ids(self) -> None:
        for args in (("bad id", ("ev-9",)), ("F-9", ("bad id",)), ("F-9", "abc"), ("F-9", ("ev-9", "ev-9")), (5, ("ev-9",))):
            with self.subTest(args), self.assertRaises(ValueError):
                self.ledger.add_finding(1, *args)  # type: ignore[arg-type]

    def test_a_finding_added_twice_or_with_a_used_eval_is_refused(self) -> None:
        self.assertEqual(self.ledger.add_finding(1, "F-1", ("ev-5",)), ["duplicate-finding:F-1"])
        self.assertEqual(self.ledger.add_finding(1, "F-2", ("ev-1",)), ["eval-reused:ev-1"])
        self.assertEqual(self.ledger.add_finding(1, "F-2", ("base-1",)), ["eval-reused:base-1"])
        self.assertEqual(self.ledger.add_finding(2, "F-2", ("ev-2",)), ["round-not-open"])
        with self.assertRaises(ValueError):
            self.ledger.add_finding(1, "F-3", ())

    def test_a_result_needs_a_valid_status_and_snapshot(self) -> None:
        for args in (("ev-1", S1, "pass"), ("ev-1", "abc", "passed"), ("bad id", S1, "passed"), ("ev-1", S1, None), (5, S1, "passed")):
            with self.subTest(args), self.assertRaises(ValueError):
                self.ledger.record(*args)  # type: ignore[arg-type]


class ThreeRounds(Barrier):
    def test_round_two_must_keep_round_one_green_on_its_own_snapshot(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",)))
        self.pass_all(S2, "ev-2", "base-2")
        self.assertEqual(self.close(2), ["eval-stale:base-1", "eval-stale:ev-1"])  # passed on S1, never re-run on S2
        self.pass_all(S2, "ev-1", "base-1")
        self.assertEqual(self.close(2), [])

    def test_inherited_evals_are_the_union_of_every_earlier_round(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.run_round(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",))
        self.assertEqual(self.ledger.inherited(3), {"ev-1", "base-1", "ev-2", "base-2"})
        self.assertEqual(self.ledger.inherited(1), set())

    def test_round_three_needs_a_perfect_score(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.run_round(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",))
        self.ledger.open_round(plan(3, S3, {"F-3": ("ev-3",)}, baseline=("base-3",)))
        self.pass_all(S3, "ev-1", "base-1", "ev-2", "base-2", "ev-3", "base-3")
        self.assertEqual(self.close(3, scores=scores(crit_4=9), reported_total=99), ["score-below-100"])
        self.assertFalse(self.ledger.closed(3))
        self.assertEqual(self.close(3), [])
        self.assertEqual([self.ledger.closed(n) for n in (1, 2, 3)], [True, True, True])

    def test_the_initial_and_final_scores_are_both_kept(self) -> None:
        self.ledger.open_round(plan())
        self.assertEqual(self.ledger.record_initial(1, scores(crit_1=6), 96), [])
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.assertEqual((self.ledger.initial(1), self.ledger.final(1)), (scores(crit_1=6), TENS))

    def test_the_scores_a_caller_reads_cannot_change_the_ledger(self) -> None:
        self.ledger.open_round(plan())
        self.ledger.record_initial(1, scores(crit_1=6), 96)
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.ledger.initial(1)["crit-1"] = 0  # type: ignore[index]
        self.ledger.final(1)["crit-1"] = 0  # type: ignore[index]
        self.assertEqual((self.ledger.initial(1), self.ledger.final(1)), (scores(crit_1=6), TENS))
        self.assertEqual((self.ledger.initial(9), self.ledger.final(9)), (None, None))

    def test_an_initial_score_cannot_be_recorded_for_a_closed_round_or_with_other_criteria(self) -> None:
        self.ledger.open_round(plan())
        self.assertEqual(self.ledger.record_initial(1, {f"other-{n}": 10 for n in range(1, 11)}, 100), ["scores-invalid"])
        self.pass_all(S1, "ev-1", "base-1")
        self.close(1)
        self.assertEqual(self.ledger.record_initial(1, TENS, 100), ["round-closed"])

    def test_an_initial_score_with_a_wrong_total_is_rejected_and_not_kept(self) -> None:
        self.ledger.open_round(plan())
        self.assertEqual(self.ledger.record_initial(1, scores(crit_1=6), 100), ["total-mismatch"])
        self.assertIsNone(self.ledger.initial(1))
        self.assertEqual(self.ledger.record_initial(2, TENS, 100), ["round-not-open"])


class ViewTests(Barrier):
    def test_a_missing_round_has_no_view(self) -> None:
        self.assertIsNone(self.ledger.view(1))

    def test_a_view_is_a_read_only_copy_of_the_round(self) -> None:
        self.ledger.open_round(plan())
        self.ledger.record_initial(1, scores(crit_1=6), 96)
        view = self.ledger.view(1)
        self.assertEqual((view.number, view.snapshot, view.closed, view.baseline, view.verdict), (1, S1, False, ("base-1",), None))
        self.assertEqual((dict(view.findings), dict(view.initial), view.final), ({"F-1": ("ev-1",)}, scores(crit_1=6), None))
        for target in (view.findings, view.initial):
            with self.assertRaises(TypeError):
                target["x"] = 1  # type: ignore[index]
        self.ledger.add_finding(1, "F-2", ("ev-2",))
        self.assertNotIn("F-2", view.findings)  # a view does not follow the ledger

    def test_a_closed_round_shows_its_final_scores_and_verdict(self) -> None:
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        view = self.ledger.view(1)
        self.assertEqual((view.closed, dict(view.final), view.verdict), (True, TENS, "jv-1"))
        with self.assertRaises(TypeError):
            view.final["crit-1"] = 0  # type: ignore[index]


class RegressionTests(Barrier):
    """RT-12: inject a required regression from an earlier round into round 3."""

    def setUp(self) -> None:
        super().setUp()
        self.run_round(1, S1, {"F-1": ("ev-1",)})
        self.run_round(2, S2, {"F-2": ("ev-2",)}, baseline=("base-2",))
        self.ledger.open_round(plan(3, S3, {"F-3": ("ev-3",)}, baseline=("base-3",)))
        self.pass_all(S3, "ev-2", "base-2", "ev-3", "base-3", "base-1")

    def test_a_regression_of_a_round_one_eval_reopens_round_one_and_voids_the_rest(self) -> None:
        got = self.ledger.report_regression("ev-1", S3)
        self.assertEqual(got, Reopening(1, (2, 3), ("base-1", "base-2", "base-3", "ev-1", "ev-2", "ev-3")))
        self.assertEqual([self.ledger.closed(n) for n in (1, 2, 3)], [False, False, False])
        self.assertEqual(self.ledger.rounds(), [1])

    def test_nothing_advances_until_the_reopened_round_is_rebased_and_verified_again(self) -> None:
        self.ledger.report_regression("ev-1", S3)
        self.assertEqual(self.ledger.open_round(plan(2, S4, {"F-2": ("ev-2",)}, baseline=("base-2",))), ["previous-round-open"])
        self.assertEqual(self.close(1), ["needs-rebase"])
        self.assertEqual(self.ledger.rebase(1, S1), ["snapshot-unchanged"])  # the same candidate cannot be re-verified into a pass
        self.assertEqual(self.ledger.rebase(1, S4), [])
        self.assertEqual(self.close(1), ["eval-missing:base-1", "eval-missing:ev-1"])  # the old passes were invalidated
        self.pass_all(S4, "ev-1", "base-1")
        self.assertEqual(self.close(1), [])
        self.assertEqual(self.ledger.open_round(plan(2, sha(b"snapshot 5"), {"F-9": ("ev-9",)}, baseline=("base-9",))), [])

    def test_the_rounds_that_were_voided_must_be_planned_again_with_fresh_evidence(self) -> None:
        self.ledger.report_regression("ev-1", S3)
        self.ledger.rebase(1, S4)
        self.pass_all(S4, "ev-1", "base-1")
        self.close(1)
        S5 = sha(b"snapshot 5")
        self.assertEqual(self.ledger.open_round(plan(2, S5, {"F-2": ("ev-2",)}, baseline=("base-2",))), [])  # the same plan, as a new one
        # round 1 passed on S4 and round 2 has nothing at all: no result from before the regression was carried over
        self.assertEqual(self.close(2), ["eval-missing:base-2", "eval-missing:ev-2", "eval-stale:base-1", "eval-stale:ev-1"])

    def test_a_regression_of_a_round_two_eval_leaves_round_one_closed_with_its_evidence(self) -> None:
        got = self.ledger.report_regression("ev-2", S3)
        self.assertEqual((got.round, got.voided), (2, (3,)))
        self.assertEqual([self.ledger.closed(n) for n in (1, 2)], [True, False])
        self.assertEqual((self.ledger.result("ev-1", S1), self.ledger.result("ev-2", S2), self.ledger.result("ev-2", S3)), ("passed", None, None))
        self.assertEqual((self.ledger.final(1), self.ledger.final(2)), (TENS, None))

    def test_a_regression_reopens_the_latest_round_too_when_it_was_already_closed(self) -> None:
        self.pass_all(S3, "ev-1")
        self.assertEqual(self.close(3), [])
        got = self.ledger.report_regression("ev-3", S4)
        self.assertEqual((got.round, got.voided), (3, ()))
        self.assertEqual(self.close(3), ["needs-rebase"])
        self.assertEqual((self.ledger.rebase(3, S4), self.ledger.closed(3), self.ledger.final(3)), ([], False, None))

    def test_the_failure_is_the_round_s_own_result_and_blocks_closure(self) -> None:
        self.ledger.report_regression("ev-3", S3)
        self.assertEqual(self.ledger.result("ev-3", S3), "failed")
        self.assertEqual(self.close(3), ["eval-failed:ev-3", "eval-stale:ev-1"])

    def test_an_eval_a_later_round_lists_again_belongs_to_the_round_that_planned_it(self) -> None:
        ledger = Ledger("root-5")
        ledger.open_round(plan(1))
        ledger.record("ev-1", S1, "passed")
        ledger.record("base-1", S1, "passed")
        ledger.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1")
        ledger.open_round(plan(2, S2, {"F-2": ("ev-2",)}, baseline=("base-1",)))  # base-1 listed again
        got = ledger.report_regression("base-1", S3)
        self.assertEqual((got.round, got.voided), (1, (2,)))

    def test_a_regression_on_a_snapshot_no_round_used_is_kept_as_a_fact(self) -> None:
        self.ledger.report_regression("ev-1", S4)
        self.assertEqual(self.ledger.result("ev-1", S4), "failed")

    def test_a_regression_in_the_current_round_only_fails_that_round(self) -> None:
        got = self.ledger.report_regression("ev-3", S3)
        self.assertEqual(got, Reopening(3, (), ()))
        self.assertEqual([self.ledger.closed(n) for n in (1, 2, 3)], [True, True, False])

    def test_a_regression_of_an_eval_nobody_planned_is_refused_and_changes_nothing(self) -> None:
        with self.assertRaises(ValueError):
            self.ledger.report_regression("ev-unknown", S3)
        self.assertIsNone(self.ledger.result("ev-unknown", S3))
        with self.assertRaises(ValueError):
            self.ledger.report_regression("ev-1", "abc")
        self.assertEqual([self.ledger.closed(n) for n in (1, 2, 3)], [True, True, False])
        self.assertEqual(self.ledger.rounds(), [1, 2, 3])

    def test_a_rebase_needs_a_valid_snapshot(self) -> None:
        self.ledger.report_regression("ev-1", S3)
        with self.assertRaises(ValueError):
            self.ledger.rebase(1, "abc")
        self.assertEqual(self.ledger.rebase(1, S4), [])

    def test_a_round_that_is_still_open_cannot_be_rebased(self) -> None:
        self.assertEqual(self.ledger.rebase(3, S4), ["not-reopened"])
        self.assertEqual(self.ledger.rebase(7, S4), ["round-not-open"])


if __name__ == "__main__":
    unittest.main()
