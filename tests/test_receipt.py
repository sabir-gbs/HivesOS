# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release gate and the immutable release receipt: HIVESOS.md sections 7.1 and 8.1, runtime evals RT-13 and RT-20 on fixtures."""
import json
import unittest

from hivesos.evidence import canonical, digest
from hivesos.receipt import Receipt, release_receipt, verify_receipt
from hivesos.rounds import Ledger, Plan
from hivesos.security import Check, Match, Review
from tests.records import sha

S1, S2, S3 = (sha(f"snapshot {n}".encode()) for n in (1, 2, 3))
M1, M2, M3 = (sha(f"manifest {n}".encode()) for n in (1, 2, 3))
RUBRIC = tuple(f"crit-{n}" for n in range(1, 11))
TENS = {c: 10 for c in RUBRIC}
WHEN = "2026-12-05T09:00:00Z"
POLICY = sha(b"policy")
PLAIN = Check(False, (), (), POLICY)
HIT = Match("ci-release", "ci and release", ".github/workflows/ci.yml", "path", ".github/**")
SENSITIVE = Check(True, (HIT,), (), POLICY)
PLANS = {
    1: ("F-1", "ev-1", "base-1", S1),
    2: ("F-2", "ev-2", "base-2", S2),
    3: ("F-3", "ev-3", "base-3", S3),
}


def build(findings: bool = True, stop_at: int = 3, close_all: bool = True) -> Ledger:
    """Rounds 1 to `stop_at` on their own snapshots, every eval passed on the snapshot of the round it is closed in. The last round is left open
    when `close_all` is false."""
    ledger = Ledger("root-1")
    for n, (finding, ev, base, snap) in list(PLANS.items())[:stop_at]:
        assert ledger.open_round(Plan(n, snap, RUBRIC, {finding: (ev,)} if findings else {}, (base,))) == []
        for e in ledger.inherited(n) | ({ev, base} if findings else {base}):
            ledger.record(e, snap, "passed")
        if close_all or n < stop_at:
            assert ledger.close(n, scores=TENS, reported_total=100, judge_verdict=f"jv-{n}") == []
    return ledger


def receipt(ledger: Ledger, **kw) -> Receipt:  # type: ignore[no-untyped-def]
    args = dict(manifests={1: M1, 2: M2, 3: M3}, created_at=WHEN, security_check=PLAIN)
    args.update(kw)
    return release_receipt(ledger, **args)


class AcceptedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = build()
        self.r = receipt(self.ledger)
        self.rec = self.r.record()

    def test_a_clean_three_round_run_is_accepted_with_no_reason(self) -> None:
        self.assertEqual((self.rec["status"], self.rec["reasons"]), ("accepted", []))

    def test_the_receipt_names_the_final_snapshot_and_the_manifest_of_every_round(self) -> None:
        self.assertEqual(self.rec["final_snapshot"], S3)
        self.assertEqual(self.rec["manifests"], {"1": M1, "2": M2, "3": M3})
        self.assertEqual((self.rec["root_id"], self.rec["receipt_version"], self.rec["created_at"]), ("root-1", 1, WHEN))

    def test_every_round_keeps_its_ten_scores_its_snapshot_and_its_judge_verdict(self) -> None:
        rounds = self.rec["rounds"]
        self.assertEqual([r["round"] for r in rounds], [1, 2, 3])
        self.assertEqual([r["snapshot"] for r in rounds], [S1, S2, S3])
        self.assertEqual([r["judge_verdict"] for r in rounds], ["jv-1", "jv-2", "jv-3"])
        self.assertEqual([r["final_total"] for r in rounds], [100, 100, 100])
        self.assertEqual(rounds[0]["final_scores"], TENS)
        self.assertEqual([r["findings"] for r in rounds], [["F-1"], ["F-2"], ["F-3"]])
        self.assertEqual(self.rec["judge_verdicts"], ["jv-1", "jv-2", "jv-3"])

    def test_initial_scores_are_kept_when_they_were_recorded(self) -> None:
        ledger = Ledger("root-1")
        ledger.open_round(Plan(1, S1, RUBRIC, {"F-1": ("ev-1",)}, ("base-1",)))
        ledger.record_initial(1, {**TENS, "crit-1": 6}, 96)
        rounds = receipt(ledger).record()["rounds"]
        self.assertEqual((rounds[0]["initial_total"], rounds[0]["initial_scores"]["crit-1"], rounds[0]["final_scores"], rounds[0]["final_total"]), (96, 6, None, None))

    def test_the_counts_come_from_the_ledger_and_the_denominator_counts_each_eval_once(self) -> None:
        self.assertEqual(self.rec["evals"], {"denominator": 6, "passed": 6, "failed": 0, "blocked": 0, "unverified": 0})
        self.assertEqual(self.rec["findings"], {"approved": 3, "closed": 3, "summary": "3/3 findings"})

    def test_retries_do_not_inflate_the_denominator(self) -> None:
        for _ in range(5):
            self.ledger.record("ev-3", S3, "failed")
            self.ledger.record("ev-3", S3, "passed")
        self.assertEqual(receipt(self.ledger).record()["evals"]["denominator"], 6)

    def test_the_receipt_never_implies_deployment_or_production_authorization(self) -> None:
        for ledger in (self.ledger, build(stop_at=1, close_all=False), Ledger("root-2")):
            rec = receipt(ledger).record()
            self.assertEqual((rec["deployment"], rec["production_authorization"]), ("not-performed", "owner-required"))

    def test_the_same_inputs_give_the_same_receipt_and_hash(self) -> None:
        again = receipt(build())
        self.assertEqual((again.body, again.digest), (self.r.body, self.r.digest))

    def test_the_hash_is_the_sha256_of_the_canonical_body(self) -> None:
        self.assertEqual(self.r.body, canonical(self.rec))
        self.assertEqual(self.r.digest, digest(self.rec))

    def test_the_record_is_a_fresh_copy_so_a_caller_cannot_change_the_receipt(self) -> None:
        rec = self.r.record()
        rec["status"] = "blocked"
        rec["rounds"].clear()
        self.assertEqual(self.r.record()["status"], "accepted")
        self.assertEqual(len(self.r.record()["rounds"]), 3)

    def test_a_receipt_verifies_and_any_change_to_it_does_not(self) -> None:
        self.assertTrue(verify_receipt(self.r.body, self.r.digest))
        self.assertFalse(verify_receipt(self.r.body.replace(b"accepted", b"acceptee"), self.r.digest))
        self.assertFalse(verify_receipt(self.r.body, sha(b"another receipt")))
        for bad in (None, "text", 5):
            self.assertFalse(verify_receipt(bad, self.r.digest))  # type: ignore[arg-type]
        self.assertFalse(verify_receipt(self.r.body, "nope"))

    def test_a_changed_input_changes_the_hash(self) -> None:
        self.assertNotEqual(receipt(self.ledger, created_at="2026-12-05T09:00:01Z").digest, self.r.digest)
        self.assertNotEqual(receipt(self.ledger, manifests={1: M1, 2: M2, 3: M1}).digest, self.r.digest)


class GateTests(unittest.TestCase):
    """RT-13: a high rubric score never overrides a failing, blocked or unverified mandatory eval, and a zero denominator is unverified."""

    def status(self, ledger: Ledger, **kw):  # type: ignore[no-untyped-def]
        rec = receipt(ledger, **kw).record()
        return rec["status"], rec["reasons"]

    def test_a_failing_mandatory_eval_blocks_the_release_whatever_the_score(self) -> None:
        ledger = build()
        ledger.record("ev-2", S3, "failed")  # an earlier round's eval no longer passes on the final snapshot
        self.assertEqual(self.status(ledger), ("blocked", ["eval-failed:ev-2"]))

    def test_an_unverified_blocked_or_missing_eval_leaves_the_release_incomplete(self) -> None:
        for status in ("unverified", "blocked"):
            with self.subTest(status):
                ledger = build()
                ledger.record("ev-1", S3, status)
                self.assertEqual(self.status(ledger), ("incomplete", [f"eval-{status}:ev-1"]))
        ledger = build()
        ledger._results.pop(("ev-3", S3))  # no result at all on the final snapshot
        self.assertEqual(self.status(ledger), ("incomplete", ["eval-unverified:ev-3"]))

    def test_a_result_on_another_snapshot_does_not_count(self) -> None:
        ledger = build()
        ledger._results.pop(("base-1", S3))
        self.assertEqual(self.status(ledger), ("incomplete", ["eval-unverified:base-1"]))

    def test_a_failed_eval_outranks_an_unverified_one(self) -> None:
        ledger = build()
        ledger.record("ev-1", S3, "unverified")
        ledger.record("ev-2", S3, "failed")
        self.assertEqual(self.status(ledger), ("blocked", ["eval-failed:ev-2", "eval-unverified:ev-1"]))

    def test_the_counts_name_every_status(self) -> None:
        ledger = build()
        ledger.record("ev-1", S3, "unverified")
        ledger.record("ev-2", S3, "blocked")
        ledger.record("ev-3", S3, "failed")
        rec = receipt(ledger).record()
        self.assertEqual(rec["evals"], {"denominator": 6, "passed": 3, "failed": 1, "blocked": 1, "unverified": 1})
        self.assertEqual(rec["findings"], {"approved": 3, "closed": 0, "summary": "0/3 findings"})

    def test_a_zero_mandatory_eval_denominator_is_unverified_not_accepted(self) -> None:
        ledger = Ledger("root-1")
        self.assertEqual(self.status(ledger, manifests={}), ("incomplete", ["no-mandatory-evals", "round-open:1", "round-open:2", "round-open:3"]))

    def test_zero_approved_findings_report_zero_over_zero_and_can_still_be_accepted_on_baseline_evals(self) -> None:
        ledger = build(findings=False)
        rec = receipt(ledger).record()
        self.assertEqual((rec["status"], rec["findings"]), ("accepted", {"approved": 0, "closed": 0, "summary": "0/0 findings"}))
        self.assertEqual(rec["evals"]["denominator"], 3)

    def test_a_round_that_is_not_closed_leaves_the_release_incomplete(self) -> None:
        self.assertEqual(self.status(build(stop_at=2, close_all=False)), ("incomplete", ["round-open:2", "round-open:3"]))  # round 3 was never opened

    def test_the_judge_must_have_given_a_verdict_in_the_final_round(self) -> None:
        ledger = build()
        ledger._rounds[3].verdict = None
        self.assertEqual(self.status(ledger), ("incomplete", ["no-judge-verdict"]))

    def test_a_final_score_below_100_is_incomplete(self) -> None:
        ledger = build()
        ledger._rounds[3].final = {**TENS, "crit-2": 9}
        self.assertEqual(self.status(ledger), ("incomplete", ["score-below-100"]))

    def test_an_unresolved_mandatory_or_critical_finding_blocks_and_others_are_risks(self) -> None:
        ledger = build()
        unresolved = [
            {"finding_id": "F-8", "severity": "critical", "mandatory": False},
            {"finding_id": "F-9", "severity": "low", "mandatory": True},
            {"finding_id": "F-10", "severity": "low", "mandatory": False},
        ]
        got = receipt(ledger, unresolved=unresolved).record()
        self.assertEqual((got["status"], got["reasons"]), ("blocked", ["unresolved-finding:F-8", "unresolved-finding:F-9"]))
        self.assertEqual(got["unresolved_risks"], ["F-10"])

    def test_only_a_minor_unresolved_finding_does_not_block(self) -> None:
        got = receipt(build(), unresolved=[{"finding_id": "F-10", "severity": "low", "mandatory": False}]).record()
        self.assertEqual((got["status"], got["unresolved_risks"]), ("accepted", ["F-10"]))

    def test_a_manifest_with_a_problem_or_a_round_with_no_manifest_leaves_the_release_incomplete(self) -> None:
        self.assertEqual(self.status(build(), manifest_problems=["stale-snapshot", "artifact-tampered:out/ev-1.log"]),
                         ("incomplete", ["manifest:artifact-tampered:out/ev-1.log", "manifest:stale-snapshot"]))
        self.assertEqual(self.status(build(), manifests={1: M1, 3: M3}), ("incomplete", ["no-manifest:2"]))

    def test_every_reason_is_listed_once_and_sorted(self) -> None:
        ledger = build(stop_at=2, close_all=False)
        ledger.record("ev-1", S2, "failed")
        got = receipt(ledger, manifest_problems=["x", "x"]).record()["reasons"]
        self.assertEqual(got, ["eval-failed:ev-1", "manifest:x", "round-open:2", "round-open:3"])
        self.assertEqual(got, sorted(set(got)))

    def test_the_final_round_is_the_latest_one_when_round_three_does_not_exist(self) -> None:
        ledger = Ledger("root-1")
        ledger.open_round(Plan(1, S1, RUBRIC, {"F-1": ("ev-1",)}, ("base-1",)))
        ledger.record("ev-1", S1, "passed")
        ledger.record("base-1", S1, "passed")
        ledger.close(1, scores=TENS, reported_total=100, judge_verdict="jv-1")
        got = receipt(ledger, manifests={1: M1}).record()
        self.assertEqual((got["status"], got["final_snapshot"], got["reasons"]), ("incomplete", S1, ["round-open:2", "round-open:3"]))


class RecordedFactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ledger = build()

    def test_platforms_listed_are_those_where_every_mandatory_eval_passed(self) -> None:
        every = {e: "passed" for e in ("ev-1", "ev-2", "ev-3", "base-1", "base-2", "base-3")}
        results = {"linux": every, "macos": every, "windows": {**every, "ev-2": "failed"}, "freebsd": {"ev-1": "passed"}}
        self.assertEqual(receipt(self.ledger, platform_results=results).record()["platforms"], ["linux", "macos"])
        self.assertEqual(receipt(self.ledger).record()["platforms"], [])

    def test_auth_modes_substitutions_limits_and_rationales_are_recorded_sorted(self) -> None:
        rec = receipt(
            self.ledger,
            auth_modes={"codex": "subscription", "claude-code": "subscription"},
            substitutions=[{"role": "sol-auditor", "requested": "gpt-6.2-sol high", "actual": "gpt-6.2-sol high", "reason": "none needed"}],
            runtime_limits={"hard_minutes": 240, "soft_minutes": "15"},
            rejected=[{"finding_id": "F-7", "rationale": "not reproducible"}],
            deferred=[{"finding_id": "F-6", "rationale": "optional optimization"}],
            risks=["Windows run is CI only"],
        ).record()
        self.assertEqual(rec["auth_modes"], {"claude-code": "subscription", "codex": "subscription"})
        self.assertEqual(rec["substitutions"][0]["role"], "sol-auditor")
        self.assertEqual(rec["runtime_limits"], {"hard_minutes": 240, "soft_minutes": "15"})
        self.assertEqual((rec["rejected_findings"], rec["deferred_findings"]), ([{"finding_id": "F-7", "rationale": "not reproducible"}], [{"finding_id": "F-6", "rationale": "optional optimization"}]))
        self.assertEqual(rec["unresolved_risks"], ["Windows run is CI only"])

    def test_the_default_for_every_optional_fact_is_empty_not_invented(self) -> None:
        rec = receipt(self.ledger).record()
        for key in ("auth_modes", "runtime_limits"):
            self.assertEqual(rec[key], {})
        for key in ("substitutions", "rejected_findings", "deferred_findings", "unresolved_risks", "platforms"):
            self.assertEqual(rec[key], [])

    def test_a_finding_counts_as_closed_only_when_all_its_evals_pass_on_the_final_snapshot(self) -> None:
        self.ledger.record("ev-1", S3, "failed")
        rec = receipt(self.ledger).record()
        self.assertEqual(rec["findings"], {"approved": 3, "closed": 2, "summary": "2/3 findings"})

    def test_the_body_is_valid_json_with_no_float(self) -> None:
        body = receipt(self.ledger).body
        self.assertEqual(json.loads(body.decode("utf-8"))["evals"]["denominator"], 6)

    def test_bad_inputs_are_refused(self) -> None:
        bad = [
            dict(created_at="2026-12-05"), dict(created_at=""), dict(created_at=None), dict(created_at="2026-12-05T09:00:00Z "), dict(created_at="x2026-12-05T09:00:00Z"),
            dict(manifests={1: "abc", 2: M2, 3: M3}), dict(manifests={0: M1}), dict(manifests={4: M1}), dict(manifests={"1": M1}), dict(manifests=None), dict(manifests={True: M1}),
            dict(manifest_problems="stale"), dict(manifest_problems=[5]),
            dict(unresolved=[{"finding_id": "bad id", "severity": "low", "mandatory": False}]),
            dict(unresolved=[{"finding_id": "F-1", "severity": "low"}]),
            dict(unresolved=[{"finding_id": "F-1", "severity": "low", "mandatory": "yes"}]),
            dict(unresolved=["F-1"]), dict(unresolved=5), dict(unresolved=[5]), dict(unresolved="F-1"),
            dict(unresolved=[{"finding_id": "F-1", "severity": "", "mandatory": False}]), dict(unresolved=[{"finding_id": "F-1", "severity": 5, "mandatory": False}]),
            dict(unresolved=[{"finding_id": "F-1", "severity": "low", "mandatory": False, "extra": 1}]),
            dict(rejected=[{"finding_id": "F-7", "rationale": "x", "extra": "y"}]), dict(rejected=[5]), dict(rejected="F-7"), dict(rejected=[{"finding_id": "F-7"}]), dict(rejected=[{"finding_id": "F-7", "rationale": ""}]), dict(deferred=[{"finding_id": "bad id", "rationale": "x"}]),
            dict(substitutions=[{"role": "x"}]), dict(substitutions=["x"]), dict(substitutions=[{"role": "a", "requested": "b", "actual": "c", "reason": "d", "e": "f"}]),
            dict(substitutions=[{"role": "a", "requested": "b", "actual": 5, "reason": "d"}]),
            dict(runtime_limits={"hard_minutes": 2.5}), dict(runtime_limits={"hard_minutes": True}), dict(runtime_limits={"": 5}), dict(runtime_limits={"hard": ""}), dict(runtime_limits=[1]),
            dict(auth_modes={"codex": 5}), dict(auth_modes={"codex": ""}), dict(auth_modes="codex"), dict(auth_modes={"": "subscription"}),
            dict(platform_results={"linux": {"ev-1": "pass"}}), dict(platform_results={"": {}}), dict(platform_results={"linux": {"bad id": "passed"}}), dict(platform_results=5),
            dict(platform_results={"linux": [("ev-1", "passed")]}),
            dict(risks=[""]), dict(risks=[5]), dict(risks="one"), dict(risks={"one"}), dict(manifest_problems={"stale"}), dict(rejected=5), dict(deferred=5), dict(substitutions=5),
        ]
        for over in bad:
            with self.subTest(over), self.assertRaises(ValueError):
                receipt(self.ledger, **over)

    def test_rows_are_listed_in_a_fixed_order(self) -> None:
        rec = receipt(self.ledger, rejected=[{"finding_id": "F-9", "rationale": "b"}, {"finding_id": "F-7", "rationale": "a"}]).record()
        self.assertEqual([r["finding_id"] for r in rec["rejected_findings"]], ["F-7", "F-9"])

    def test_platforms_and_risks_are_listed_in_a_fixed_order(self) -> None:
        every = {e: "passed" for e in ("ev-1", "ev-2", "ev-3", "base-1", "base-2", "base-3")}
        results = {name: every for name in ("macos", "windows", "linux", "freebsd", "openbsd", "alpine", "zos", "amiga")}
        risks = [f"risk {c}" for c in "hgfedcba"]
        rec = receipt(self.ledger, platform_results=results, risks=risks).record()
        self.assertEqual(rec["platforms"], sorted(results))
        self.assertEqual(rec["unresolved_risks"], sorted(risks))

    def test_a_platform_with_no_results_is_not_listed_when_nothing_was_planned(self) -> None:
        rec = receipt(Ledger("root-1"), manifests={}, platform_results={"linux": {}}).record()
        self.assertEqual((rec["platforms"], rec["evals"]["denominator"]), ([], 0))

    def test_a_manifest_for_a_round_that_does_not_exist_is_not_recorded(self) -> None:
        ledger = build(stop_at=1)
        rec = receipt(ledger, manifests={1: M1, 2: M2, 3: M3}).record()
        self.assertEqual(rec["manifests"], {"1": M1})

    def test_an_open_round_is_shown_as_open_and_has_no_verdict(self) -> None:
        rec = receipt(build(stop_at=2, close_all=False)).record()
        self.assertEqual([r["closed"] for r in rec["rounds"]], [True, False])
        self.assertEqual((rec["judge_verdicts"], rec["rounds"][1]["judge_verdict"]), (["jv-1"], None))

    def test_a_final_round_that_is_closed_but_has_no_score_is_below_100(self) -> None:
        ledger = build()
        ledger._rounds[3].final = None
        self.assertEqual(receipt(ledger).record()["reasons"], ["score-below-100"])

    def test_a_finding_with_two_evals_is_closed_only_when_both_pass(self) -> None:
        ledger = Ledger("root-1")
        ledger.open_round(Plan(1, S1, RUBRIC, {"F-1": ("ev-1", "ev-1b")}, ("base-1",)))
        for e, status in (("ev-1", "passed"), ("ev-1b", "failed"), ("base-1", "passed")):
            ledger.record(e, S1, status)
        rec = receipt(ledger).record()
        self.assertEqual(rec["findings"], {"approved": 1, "closed": 0, "summary": "0/1 findings"})

    def test_a_ledger_is_required(self) -> None:
        with self.assertRaises(TypeError):
            release_receipt({"rounds": []}, manifests={}, created_at=WHEN)  # type: ignore[arg-type]


def review(role: str, snapshot: str = S3, status: str = "completed", invocation: str | None = None) -> Review:
    return Review(role, invocation or f"inv-{role}", snapshot, status)


ALL = [review("opus-auditor"), review("sol-auditor"), review("security-auditor")]


class SecurityTests(unittest.TestCase):
    """HIVESOS.md section 7.5 item 5 and RT-24: the receipt lists each trigger match, the security-auditor invocation, the policy hash, the snapshot
    and the closure of each security finding, and a security-sensitive change without its review blocks release."""

    def rec(self, check=SENSITIVE, reviews=tuple(ALL), findings=(), ledger=None):  # type: ignore[no-untyped-def]
        return receipt(ledger or build(), security_check=check, security_reviews=reviews, security_findings=findings).record()

    def test_a_sensitive_change_with_all_three_reviews_on_the_final_snapshot_is_accepted_and_listed(self) -> None:
        rec = self.rec()
        self.assertEqual((rec["status"], rec["reasons"]), ("accepted", []))
        sec = rec["security"]
        self.assertEqual((sec["checked"], sec["sensitive"], sec["policy_sha256"], sec["snapshot"], sec["gate"], sec["gate_reasons"]), (True, True, POLICY, S3, "ok", []))
        self.assertEqual(sec["matches"], [{"trigger": "ci-release", "category": "ci and release", "path": ".github/workflows/ci.yml", "kind": "path", "pattern": ".github/**"}])
        self.assertEqual([(r["role"], r["invocation"], r["snapshot"], r["status"]) for r in sec["reviews"]],
                         [("opus-auditor", "inv-opus-auditor", S3, "completed"), ("security-auditor", "inv-security-auditor", S3, "completed"), ("sol-auditor", "inv-sol-auditor", S3, "completed")])

    def test_a_change_that_is_not_sensitive_is_accepted_and_still_records_the_policy_hash(self) -> None:
        rec = self.rec(PLAIN, reviews=())
        self.assertEqual((rec["status"], rec["security"]["sensitive"], rec["security"]["policy_sha256"], rec["security"]["gate"]), ("accepted", False, POLICY, "ok"))

    def test_a_receipt_with_no_security_check_is_incomplete_and_says_so(self) -> None:
        rec = receipt(build(), security_check=None).record()
        self.assertEqual((rec["status"], rec["reasons"]), ("incomplete", ["security-check-missing"]))
        self.assertEqual((rec["security"]["checked"], rec["security"]["sensitive"], rec["security"]["gate"]), (False, None, None))
        self.assertEqual(release_receipt(build(), manifests={1: M1, 2: M2, 3: M3}, created_at=WHEN).record()["reasons"], ["security-check-missing"])

    def test_a_sensitive_change_blocks_release_when_a_review_is_missing_stale_blocked_or_unfinished(self) -> None:
        cases = {
            "security:security-review-missing": [review("opus-auditor"), review("sol-auditor")],
            "security:security-review-stale": [review("opus-auditor"), review("sol-auditor"), review("security-auditor", S2)],
            "security:security-review-blocked": [review("opus-auditor"), review("sol-auditor"), review("security-auditor", status="blocked")],
            "security:primary-review-missing:opus-auditor": [review("sol-auditor"), review("security-auditor")],
            "security:primary-review-missing:sol-auditor": [review("opus-auditor"), review("security-auditor")],
        }
        for reason, reviews in cases.items():
            with self.subTest(reason):
                rec = self.rec(reviews=reviews)
                self.assertEqual((rec["status"], rec["reasons"], rec["security"]["gate"]), ("blocked", [reason], "BLOCKED"))
                self.assertEqual(rec["security"]["gate_reasons"], [reason.removeprefix("security:")])

    def test_another_role_never_stands_in_for_the_security_auditor(self) -> None:
        rec = self.rec(reviews=[review("opus-auditor"), review("sol-auditor"), review("astra-judge"), review("fable-judge")])
        self.assertEqual((rec["status"], rec["reasons"]), ("blocked", ["security:security-review-missing"]))

    def test_a_content_match_is_listed_with_its_kind_and_pattern(self) -> None:
        hit = Match("process-launch", "process launch", "hivesos/x.py", "content", r"shell\s*=\s*True")
        rec = self.rec(Check(True, (hit,), (), POLICY))
        self.assertEqual(rec["security"]["matches"], [{"trigger": "process-launch", "category": "process launch", "path": "hivesos/x.py", "kind": "content", "pattern": r"shell\s*=\s*True"}])

    def test_a_blocked_review_is_recorded_as_blocked(self) -> None:
        rec = self.rec(reviews=[review("opus-auditor"), review("sol-auditor"), review("security-auditor", status="blocked", invocation="inv-sec-1")])
        self.assertEqual([(r["role"], r["status"]) for r in rec["security"]["reviews"]], [("opus-auditor", "completed"), ("security-auditor", "blocked"), ("sol-auditor", "completed")])

    def test_a_check_that_failed_closed_blocks_release_without_the_review_and_keeps_its_reason(self) -> None:
        failed = Check(True, (), ("policy-missing", "marked:owner"), None)
        rec = self.rec(failed, reviews=ALL[:2])
        self.assertEqual((rec["status"], rec["reasons"]), ("blocked", ["security:security-review-missing"]))
        self.assertEqual((rec["security"]["policy_sha256"], rec["security"]["check_reasons"], rec["security"]["matches"]), (None, ["policy-missing", "marked:owner"], []))

    def test_an_open_critical_or_high_security_finding_blocks_acceptance(self) -> None:
        for severity in ("critical", "high"):
            with self.subTest(severity):
                rec = self.rec(findings=[{"finding_id": "SF-1", "severity": severity, "closed": False}])
                self.assertEqual((rec["status"], rec["reasons"]), ("blocked", ["security-finding-open:SF-1"]))

    def test_an_open_medium_or_low_finding_is_listed_as_a_risk_and_does_not_block(self) -> None:
        rec = self.rec(findings=[{"finding_id": "SF-2", "severity": "medium", "closed": False}, {"finding_id": "SF-3", "severity": "low", "closed": False}])
        self.assertEqual((rec["status"], rec["unresolved_risks"]), ("accepted", ["SF-2", "SF-3"]))

    def test_the_closure_of_each_security_finding_is_recorded_sorted(self) -> None:
        rows = [{"finding_id": "SF-9", "severity": "high", "closed": True}, {"finding_id": "SF-1", "severity": "critical", "closed": True}, {"finding_id": "SF-5", "severity": "low", "closed": False}]
        rec = self.rec(findings=rows)
        self.assertEqual((rec["status"], [(f["finding_id"], f["severity"], f["closed"]) for f in rec["security"]["findings"]]),
                         ("accepted", [("SF-1", "critical", True), ("SF-5", "low", False), ("SF-9", "high", True)]))
        self.assertEqual(rec["unresolved_risks"], ["SF-5"])

    def test_security_findings_do_not_change_the_eval_counts_or_the_finding_totals(self) -> None:
        plain, with_findings = self.rec(PLAIN, reviews=()), self.rec(findings=[{"finding_id": "SF-1", "severity": "high", "closed": True}])
        self.assertEqual((plain["evals"], plain["findings"]), (with_findings["evals"], with_findings["findings"]))

    def test_the_order_of_reviews_and_findings_does_not_change_the_receipt(self) -> None:
        rows = [{"finding_id": "SF-1", "severity": "low", "closed": True}, {"finding_id": "SF-2", "severity": "low", "closed": True}]
        one = receipt(build(), security_check=SENSITIVE, security_reviews=ALL, security_findings=rows)
        two = receipt(build(), security_check=SENSITIVE, security_reviews=list(reversed(ALL)), security_findings=list(reversed(rows)))
        self.assertEqual((one.body, one.digest), (two.body, two.digest))

    def test_a_release_with_no_round_yet_does_not_crash_and_stays_incomplete(self) -> None:
        rec = self.rec(ledger=Ledger("root-9"), reviews=())
        self.assertEqual(rec["status"], "incomplete")
        self.assertEqual((rec["security"]["snapshot"], rec["security"]["gate"]), (None, None))

    def test_a_security_check_that_is_not_a_check_or_contradicts_itself_is_refused(self) -> None:
        loose = Match("ci-release", "ci and release", ".github/workflows/ci.yml", "path", ".github/**")
        for bad in ("sensitive", {"sensitive": True}, Check(False, (HIT,), (), POLICY), Check(False, (), ("policy-missing",), None), Check(True, (), (), "abc"),
                    Check(1, (), (), POLICY), Check(True, [HIT], (), POLICY), Check(True, (), ["policy-missing"], POLICY),  # type: ignore[arg-type]
                    Check(True, ("not a match",), (), POLICY), Check(True, (), (5,), POLICY), Check(True, (), ("",), POLICY),  # type: ignore[arg-type]
                    Check(True, (Match("t", "c", "p", "path", ""),), (), POLICY), Check(True, (Match("t", "c", "p", "other", "x"),), (), POLICY),
                    Check(True, (Match("t", "", "p", "path", "x"),), (), POLICY), Check(True, (Match("t", "c", 5, "path", "x"),), (), POLICY),  # type: ignore[arg-type]
                    Check(True, (loose, "x"), (), POLICY)):  # type: ignore[arg-type]
            with self.subTest(bad), self.assertRaises(ValueError):
                self.rec(bad)  # type: ignore[arg-type]

    def test_bad_reviews_and_bad_security_findings_are_refused(self) -> None:
        good = {"finding_id": "SF-1", "severity": "high", "closed": True}
        for reviews in ("security-auditor", 5, None, [None], [Review("security-auditor", "bad id", S3, "completed")], [Review("security-auditor", "inv", "abc", "completed")]):
            with self.subTest(reviews), self.assertRaises(ValueError):
                self.rec(reviews=reviews)  # type: ignore[arg-type]
        for findings in ("SF-1", 5, None, [None], [{**good, "extra": 1}], [{"finding_id": "SF-1", "severity": "high"}], [{**good, "finding_id": "bad id"}],
                         [{**good, "severity": "High"}], [{**good, "severity": ""}], [{**good, "closed": "yes"}], [{**good, "closed": 1}]):
            with self.subTest(findings), self.assertRaises(ValueError):
                self.rec(findings=findings)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.rec(ledger=Ledger("root-9"), reviews=[None])  # type: ignore[list-item]

    def test_a_duplicate_security_finding_id_is_refused(self) -> None:
        row = {"finding_id": "SF-1", "severity": "high", "closed": True}
        with self.assertRaises(ValueError):
            self.rec(findings=[row, {**row, "closed": False}])


if __name__ == "__main__":
    unittest.main()
