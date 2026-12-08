# SPDX-License-Identifier: AGPL-3.0-or-later
"""Judge reconciliation: HIVESOS.md section 7.1 step 3 and the verdict enum, runtime eval RT-09 on fixtures."""
import unittest

from hivesos.judge import DECISIONS, Approved, Dissent, Pending, Reconciliation, Rejected, reconcile
from tests.records import evidence_record, finding_record

OPUS, SOL = "opus-auditor", "sol-auditor"
JUDGE = "inv-judge-1"


def finding(finding_id: str, role: str, **over):  # type: ignore[no-untyped-def]
    return finding_record(finding_id, **{"producer_invocation": f"inv-{role}", "disposition": "proposed", **over})


def decision(finding_id: str, kind: str = "approved", rationale: str = "the evidence reproduces", **over):  # type: ignore[no-untyped-def]
    row = {"finding_id": finding_id, "decision": kind, "rationale": rationale, "duplicate_of": None, "conflicting_evidence": "", "next_action": ""}
    row.update(over)
    return row


def audits(opus=(), sol=()):  # type: ignore[no-untyped-def]
    return {OPUS: list(opus), SOL: list(sol)}


def run(opus=(), sol=(), decisions=(), **kw) -> Reconciliation:  # type: ignore[no-untyped-def]
    return reconcile(audits(opus, sol), list(decisions), judge_invocation=kw.pop("judge_invocation", JUDGE), **kw)


def rt09() -> tuple[dict, list]:  # type: ignore[type-arg]
    """Two independent audits with a duplicate root cause, real defects and false positives."""
    opus = [finding("O-1", OPUS, severity="high", evidence="parser.py:12 accepts an empty name"), finding("O-2", OPUS, evidence="store.py:80 skips the fence"),
            finding("O-3", OPUS, evidence="the README says 2 but the code says 3")]
    sol = [finding("S-1", SOL, severity="medium", evidence="parser.py:12 has no length check"), finding("S-2", SOL, evidence="broker.py:41 leaks a lease"),
           finding("S-3", SOL, evidence="probably a race somewhere")]
    decisions = [
        decision("O-1"), decision("S-1", "duplicate", "same root cause as O-1", duplicate_of="O-1"), decision("O-2"), decision("S-2"),
        decision("O-3", "rejected", "the README is correct, the code says 2 at line 9"),
        decision("S-3", "needs-evidence", "a hypothesis with no reproduction", next_action="Reproduce it with a failing test before it is approved."),
    ]
    return audits(opus, sol), decisions


class ReconcileTests(unittest.TestCase):
    def setUp(self) -> None:
        a, d = rt09()
        self.got = reconcile(a, d, judge_invocation=JUDGE)

    def test_the_fixture_reconciles(self) -> None:
        self.assertEqual((self.got.ok, self.got.problems), (True, ()))

    def test_duplicates_merge_into_one_approved_finding_with_both_sources_and_both_evidence_texts(self) -> None:
        first = self.got.approved[0]
        self.assertEqual((first.finding_id, first.sources, first.severity, first.severities), ("O-1", ((OPUS, "O-1"), (SOL, "S-1")), "high", ("high", "medium")))
        self.assertEqual(first.evidence, ("parser.py:12 accepts an empty name", "parser.py:12 has no length check"))
        self.assertEqual([a.finding_id for a in self.got.approved], ["O-1", "O-2", "S-2"])
        self.assertEqual(self.got.duplicates, (("S-1", "O-1"),))

    def test_only_approved_findings_may_reach_a_worker(self) -> None:
        self.assertEqual({a.finding_id for a in self.got.approved}, {"O-1", "O-2", "S-2"})
        self.assertNotIn("O-3", {a.finding_id for a in self.got.approved})
        self.assertNotIn("S-3", {a.finding_id for a in self.got.approved})

    def test_a_rejected_finding_is_kept_with_its_auditor_and_rationale(self) -> None:
        self.assertEqual(self.got.rejected, (Rejected("O-3", OPUS, "the README is correct, the code says 2 at line 9"),))
        self.assertEqual(self.got.rejected_rows, [{"finding_id": "O-3", "rationale": "the README is correct, the code says 2 at line 9"}])

    def test_an_unsupported_item_waits_with_its_next_action(self) -> None:
        self.assertEqual(self.got.pending, (Pending("S-3", "needs-evidence", "Reproduce it with a failing test before it is approved."),))

    def test_a_disagreement_on_severity_is_kept_as_dissent(self) -> None:
        self.assertEqual(self.got.dissent, (Dissent("severity", "O-1", "opus-auditor=high, sol-auditor=medium"),))

    def test_conflicting_evidence_is_kept_with_the_auditor_that_raised_it(self) -> None:
        a, d = rt09()
        d[4] = decision("O-3", "rejected", "the README is correct", conflicting_evidence="README.md:3 says 2, parser.py:9 says 3")
        got = reconcile(a, d, judge_invocation=JUDGE)
        self.assertIn(Dissent("conflicting-evidence", "O-3", "opus-auditor: README.md:3 says 2, parser.py:9 says 3"), got.dissent)

    def test_the_order_of_audits_and_decisions_does_not_change_the_result(self) -> None:
        a, d = rt09()
        shuffled = reconcile({SOL: list(reversed(a[SOL])), OPUS: list(reversed(a[OPUS]))}, list(reversed(d)), judge_invocation=JUDGE)
        self.assertEqual(shuffled, self.got)

    def test_two_clean_audits_with_no_findings_reconcile_to_nothing(self) -> None:
        got = run()
        self.assertEqual((got.ok, got.approved, got.rejected, got.pending, got.dissent), (True, (), (), (), ()))


class ChainTests(unittest.TestCase):
    def test_a_duplicate_of_a_duplicate_resolves_to_the_approved_root(self) -> None:
        opus = [finding("O-1", OPUS), finding("O-2", OPUS)]
        sol = [finding("S-1", SOL)]
        got = run(opus, sol, [decision("O-1"), decision("O-2", "duplicate", "same", duplicate_of="O-1"), decision("S-1", "duplicate", "same", duplicate_of="O-2")])
        self.assertEqual((got.ok, got.approved[0].sources, got.duplicates), (True, ((OPUS, "O-1"), (OPUS, "O-2"), (SOL, "S-1")), (("O-2", "O-1"), ("S-1", "O-1"))))


class OrderTests(unittest.TestCase):
    """Results come out sorted whatever order the audits and decisions arrive in."""

    def test_sources_are_sorted_by_auditor_then_id_even_when_the_root_sorts_last(self) -> None:
        got = run([finding("O-1", OPUS)], [finding("S-1", SOL)], [decision("S-1"), decision("O-1", "duplicate", "same", duplicate_of="S-1")])
        self.assertEqual(got.approved[0].sources, ((OPUS, "O-1"), (SOL, "S-1")))

    def test_severities_and_dissent_are_sorted(self) -> None:
        opus = [finding("O-1", OPUS, severity="critical"), finding("O-2", OPUS, severity="medium"), finding("O-3", OPUS, severity="low")]
        sol = [finding("S-1", SOL, severity="high")]
        rows = [decision("O-1"), decision("O-3", "duplicate", "same", duplicate_of="O-1"), decision("S-1", "duplicate", "same", duplicate_of="O-1"), decision("O-2", "duplicate", "same", duplicate_of="O-1")]
        got = run(opus, sol, rows)
        self.assertEqual(got.approved[0].severities, ("critical", "high", "low", "medium"))
        self.assertEqual(got.dissent, (Dissent("severity", "O-1", "opus-auditor=critical, opus-auditor=low, opus-auditor=medium, sol-auditor=high"),))
        self.assertEqual(got.duplicates, (("O-2", "O-1"), ("O-3", "O-1"), ("S-1", "O-1")))

    def test_rejected_pending_and_dissent_rows_are_sorted_by_finding(self) -> None:
        opus = [finding("O-1", OPUS), finding("O-2", OPUS), finding("O-3", OPUS), finding("O-4", OPUS)]
        rows = [decision("O-4", "rejected", "no", conflicting_evidence="x"), decision("O-3", "rejected", "no"), decision("O-2", "escalate", next_action="ask"), decision("O-1", "blocked", next_action="wait")]
        got = run(opus, [], rows)
        self.assertEqual([r.finding_id for r in got.rejected], ["O-3", "O-4"])
        self.assertEqual([p.finding_id for p in got.pending], ["O-1", "O-2"])

    def test_dissent_is_ordered_by_kind_then_finding(self) -> None:
        opus = [finding("O-1", OPUS, severity="high"), finding("O-2", OPUS)]
        sol = [finding("S-1", SOL, severity="low")]
        rows = [decision("O-1"), decision("S-1", "duplicate", "same", duplicate_of="O-1"), decision("O-2", "rejected", "no", conflicting_evidence="README.md:3")]
        got = run(opus, sol, rows)
        self.assertEqual([(d.kind, d.finding_id) for d in got.dissent], [("conflicting-evidence", "O-2"), ("severity", "O-1")])

    def test_a_blank_conflicting_evidence_is_not_dissent(self) -> None:
        got = run([finding("O-1", OPUS)], [], [decision("O-1", conflicting_evidence="   ")])
        self.assertEqual(got.dissent, ())


class ProblemTests(unittest.TestCase):
    def assertBlocked(self, got: Reconciliation, *reasons: str) -> None:
        self.assertEqual((got.ok, got.problems), (False, tuple(sorted(reasons))))
        self.assertEqual((got.approved, got.rejected, got.duplicates, got.pending, got.dissent), ((), (), (), (), ()))  # no worker may act on an unreconciled audit

    def test_a_missing_audit_blocks_everything(self) -> None:
        got = reconcile({OPUS: [finding("O-1", OPUS)]}, [decision("O-1")], judge_invocation=JUDGE)
        self.assertBlocked(got, "audit-missing:sol-auditor")

    def test_audits_must_come_from_different_invocations(self) -> None:
        opus, sol = [finding("O-1", OPUS)], [finding("S-1", SOL, producer_invocation=f"inv-{OPUS}")]
        self.assertBlocked(run(opus, sol, [decision("O-1"), decision("S-1")]), "audit-not-independent")

    def test_the_judge_must_be_a_different_invocation_from_both_auditors(self) -> None:
        for judge in (f"inv-{OPUS}", f"inv-{SOL}"):
            with self.subTest(judge):
                self.assertBlocked(run([finding("O-1", OPUS)], [finding("S-1", SOL)], [decision("O-1"), decision("S-1")], judge_invocation=judge), "judge-not-independent")

    def test_a_finding_with_no_producer_invocation_cannot_prove_independence(self) -> None:
        self.assertBlocked(run([finding("O-1", OPUS, producer_invocation=None)], [], [decision("O-1")]), "invocation-missing:O-1")

    def test_an_invalid_finding_is_named_and_blocks(self) -> None:
        bad = finding("O-1", OPUS)
        del bad["severity"]
        self.assertBlocked(run([bad], [], []), "finding-invalid:O-1")
        self.assertBlocked(run(["not a record"], [], []), f"finding-invalid:{OPUS}#1")  # type: ignore[list-item]
        self.assertBlocked(run([{**finding("O-1", OPUS), "record_type": "evidence"}], [], []), "finding-invalid:O-1")

    def test_a_finding_id_used_by_both_auditors_blocks(self) -> None:
        self.assertBlocked(run([finding("F-1", OPUS)], [finding("F-1", SOL, producer_invocation="inv-other")], [decision("F-1")]), "finding-id-reused:F-1")

    def test_every_finding_needs_exactly_one_decision(self) -> None:
        both = [finding("O-1", OPUS)], [finding("S-1", SOL)]
        self.assertBlocked(run(*both, [decision("O-1")]), "decision-missing:S-1")
        self.assertBlocked(run(*both, [decision("O-1"), decision("S-1"), decision("S-1", "rejected", "second thoughts")]), "decision-duplicate:S-1")
        self.assertBlocked(run(*both, [decision("O-1"), decision("S-1"), decision("X-9")]), "decision-unknown:X-9")

    def test_a_decision_must_be_in_the_enum_and_carry_a_rationale(self) -> None:
        both = [finding("O-1", OPUS)], [finding("S-1", SOL)]
        self.assertBlocked(run(*both, [decision("O-1", "maybe"), decision("S-1")]), "decision-invalid:O-1")
        self.assertBlocked(run(*both, [decision("O-1", rationale=""), decision("S-1")]), "rationale-missing:O-1")
        self.assertBlocked(run(*both, [decision("O-1", rationale="  "), decision("S-1")]), "rationale-missing:O-1")

    def test_a_blank_next_action_is_missing(self) -> None:
        self.assertBlocked(run([finding("O-1", OPUS)], [], [decision("O-1", "escalate", next_action="  ")]), "next-action-missing:O-1")

    def test_a_decision_outside_the_enum_reports_only_that(self) -> None:
        self.assertBlocked(run([finding("O-1", OPUS)], [], [decision("O-1", "maybe", rationale="", duplicate_of="S-1")]), "decision-invalid:O-1")

    def test_a_malformed_row_is_numbered_from_one(self) -> None:
        self.assertBlocked(run([finding("O-1", OPUS)], [], [decision("O-1"), "junk", 5]), "decision-malformed:2", "decision-malformed:3")

    def test_a_bad_audit_role_or_a_valid_record_of_another_type_is_named(self) -> None:
        got = reconcile({"bad role": [], OPUS: [], SOL: []}, [], judge_invocation=JUDGE)
        self.assertEqual(got.problems, ("audit-invalid:bad role",))
        got = reconcile({5: [], OPUS: [], SOL: []}, [], judge_invocation=JUDGE)  # type: ignore[dict-item]
        self.assertEqual(got.problems, ("audit-invalid:5",))
        self.assertBlocked(run([evidence_record("evd-1")], [], []), f"finding-invalid:{OPUS}#1")
        self.assertBlocked(run([finding("bad id", OPUS)], [], []), f"finding-invalid:{OPUS}#1")

    def test_a_decision_that_needs_work_names_the_next_action(self) -> None:
        for kind in ("needs-evidence", "needs-eval-revision", "needs-remediation", "escalate", "blocked"):
            with self.subTest(kind):
                self.assertBlocked(run([finding("O-1", OPUS)], [], [decision("O-1", kind)]), "next-action-missing:O-1")
                got = run([finding("O-1", OPUS)], [], [decision("O-1", kind, next_action="do the thing")])
                self.assertEqual((got.ok, got.pending), (True, (Pending("O-1", kind, "do the thing"),)))

    def test_a_duplicate_names_an_approved_finding_it_repeats(self) -> None:
        opus = [finding("O-1", OPUS), finding("O-2", OPUS), finding("O-3", OPUS)]
        for rows, reasons in (
            ([decision("O-1"), decision("O-2", "duplicate", "same"), decision("O-3")], ("duplicate-of-missing:O-2",)),
            ([decision("O-1"), decision("O-2", "duplicate", "same", duplicate_of="O-2"), decision("O-3")], ("duplicate-target-invalid:O-2",)),
            ([decision("O-1"), decision("O-2", "duplicate", "same", duplicate_of="X-9"), decision("O-3")], ("duplicate-target-invalid:O-2",)),
            ([decision("O-1", "rejected", "no"), decision("O-2", "duplicate", "same", duplicate_of="O-1"), decision("O-3")], ("duplicate-target-invalid:O-2",)),
            ([decision("O-1", "duplicate", "same", duplicate_of="O-2"), decision("O-2", "duplicate", "same", duplicate_of="O-1"), decision("O-3")],
             ("duplicate-target-invalid:O-1", "duplicate-target-invalid:O-2")),
            ([decision("O-1", "duplicate", "same", duplicate_of="O-2"), decision("O-2", "duplicate", "same", duplicate_of="O-3"), decision("O-3", "duplicate", "same", duplicate_of="O-2")],
             ("duplicate-target-invalid:O-1", "duplicate-target-invalid:O-2", "duplicate-target-invalid:O-3")),
            ([decision("O-1", duplicate_of="O-2"), decision("O-2", "rejected", "no"), decision("O-3")], ("duplicate-of-unexpected:O-1",)),
            ([decision("O-1", "duplicate", "same", duplicate_of="O-2"), decision("O-2", duplicate_of="X-9"), decision("O-3")], ("duplicate-of-unexpected:O-2",)),
        ):
            with self.subTest(reasons, rows=rows):
                got = run(opus, [], rows)
                self.assertEqual((got.ok, got.problems, got.approved), (False, reasons, ()))

    def test_an_approved_finding_with_no_evidence_is_refused(self) -> None:
        self.assertBlocked(run([finding("O-1", OPUS, evidence="   ")], [], [decision("O-1")]), "approved-without-evidence:O-1")

    def test_a_rejected_finding_with_no_evidence_is_fine(self) -> None:
        got = run([finding("O-1", OPUS, evidence="   ")], [], [decision("O-1", "rejected", "no evidence given")])
        self.assertEqual((got.ok, [r.finding_id for r in got.rejected]), (True, ["O-1"]))

    def test_malformed_decisions_and_audits_never_raise(self) -> None:
        good, other = decision("O-1"), decision("S-1")
        for bad in ("decisions", 5, None, [None, good, other], [{"finding_id": "O-1"}, other], [{**good, "extra": 1}, other], [{**good, "finding_id": 5}, other], [{**good, "next_action": 5}, other],
                    [{**good, "conflicting_evidence": None}, other], [{**good, "duplicate_of": 5}, other], [{**good, "decision": "duplicate", "duplicate_of": ["O-2"]}, other]):
            with self.subTest(bad):
                got = reconcile(audits([finding("O-1", OPUS)], [finding("S-1", SOL)]), bad, judge_invocation=JUDGE)  # type: ignore[arg-type]
                self.assertFalse(got.ok)
                self.assertTrue(got.problems)
        for bad_audits in (5, None, [], {OPUS: "x", SOL: []}, {OPUS: 5, SOL: []}):
            with self.subTest(bad_audits):
                got = reconcile(bad_audits, [], judge_invocation=JUDGE)  # type: ignore[arg-type]
                self.assertFalse(got.ok)

    def test_problems_are_listed_once_each_in_sorted_order(self) -> None:
        got = run([finding("O-1", OPUS)], [finding("S-1", SOL)], [decision("S-1", "maybe"), decision("X-9")])
        self.assertEqual(got.problems, ("decision-invalid:S-1", "decision-missing:O-1", "decision-unknown:X-9"))


class MisuseTests(unittest.TestCase):
    def test_a_caller_that_passes_a_bad_judge_or_required_list_gets_a_value_error(self) -> None:
        for kw in ({"judge_invocation": ""}, {"judge_invocation": 5}, {"judge_invocation": "bad id"}, {"required": ()}, {"required": "opus-auditor"}, {"required": ("opus-auditor", "opus-auditor")}, {"required": (5,)}, {"required": ("bad id",)}, {"required": "abc"}):
            with self.subTest(kw), self.assertRaises(ValueError):
                reconcile(audits(), [], **{"judge_invocation": JUDGE, **kw})  # type: ignore[arg-type]

    def test_the_enum_is_the_specs(self) -> None:
        self.assertEqual(DECISIONS, ("approved", "rejected", "duplicate", "needs-evidence", "needs-eval-revision", "needs-remediation", "escalate", "blocked"))

    def test_the_result_types_are_values(self) -> None:
        self.assertEqual(Approved("a", "high", ("high",), (("r", "a"),), ("e",)), Approved("a", "high", ("high",), (("r", "a"),), ("e",)))

    def test_extra_audits_may_join_the_two_required_ones(self) -> None:
        a, d = rt09()
        a["security-auditor"] = [finding("X-1", "security-auditor", evidence="process.py:5 runs a shell")]
        got = reconcile(a, d + [decision("X-1")], judge_invocation=JUDGE)
        self.assertEqual((got.ok, [x.finding_id for x in got.approved]), (True, ["O-1", "O-2", "S-2", "X-1"]))
        a["security-auditor"] = []
        self.assertTrue(reconcile(a, d, judge_invocation=JUDGE).ok)

    def test_a_required_extra_audit_that_is_missing_blocks(self) -> None:
        a, d = rt09()
        got = reconcile(a, d, judge_invocation=JUDGE, required=(OPUS, SOL, "security-auditor"))
        self.assertEqual(got.problems, ("audit-missing:security-auditor",))


if __name__ == "__main__":
    unittest.main()
