# SPDX-License-Identifier: AGPL-3.0-or-later
"""Computed figures: HIVESOS.md section 7.2, runtime eval RT-21 on fixtures."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hivesos.evals import Run
from hivesos.figures import Reproduction, check_correction, check_figures, reconcile_figures, verify_calculation
from tests.records import calculation_record, evidence_record, sha

DATA, SCRIPT = b"a,1.10\nb,2.20\n", b"print('total')\n"
OUT = b"total=3.30\ncount=2\n"
VERIFIER, VERIFIER_MODEL = "inv-verifier", "claude-opus-5-5"
UNSET = object()


class Workspace(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, data in (("data/sales.csv", DATA), ("calc/total.py", SCRIPT)):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.calls: list[tuple[tuple[str, ...], Path]] = []
        self.run_result = Run(0, OUT)

    def executor(self, argv, cwd):  # type: ignore[no-untyped-def]
        self.calls.append((argv, cwd))
        if isinstance(self.run_result, Exception):
            raise self.run_result
        return self.run_result

    def verify(self, record=UNSET, **kw):  # type: ignore[no-untyped-def]
        return verify_calculation(calculation_record() if record is UNSET else record, self.root, self.executor,
                                  verifier_invocation=kw.pop("verifier_invocation", VERIFIER), verifier_model=kw.pop("verifier_model", VERIFIER_MODEL))


class ReproduceTests(Workspace):
    def test_a_clean_record_reproduces_and_yields_its_figures(self) -> None:
        got = self.verify()
        self.assertEqual((got.status, got.reasons, got.figures, got.output_sha256), ("reproduced", (), (("count", "2"), ("total", "3.30")), sha(OUT)))
        self.assertEqual(got.value("total"), "3.30")
        self.assertIsNone(got.value("missing"))

    def test_only_the_locked_argument_list_is_run_from_the_workspace(self) -> None:
        self.verify()
        self.assertEqual(self.calls, [(("python3", "-I", "calc/total.py"), self.root)])

    def test_the_analyst_never_verifies_its_own_figures(self) -> None:
        for kw in ({"verifier_invocation": "inv-analyst"}, {"verifier_model": "gpt-6.2-astra"}):
            with self.subTest(kw):
                got = self.verify(**kw)
                self.assertEqual((got.status, got.reasons), ("rejected", ("analyst-verifies-self",)))
        self.assertEqual(self.calls, [])

    def test_a_record_that_cannot_show_who_made_it_is_rejected(self) -> None:
        for field in ("producer_invocation", "actual_model"):
            with self.subTest(field):
                self.assertEqual(self.verify(calculation_record(**{field: None})).reasons, ("analyst-identity-unknown",))

    def test_an_input_that_changed_missing_or_unsafe_rejects(self) -> None:
        (self.root / "data/sales.csv").write_bytes(b"a,9.99\n")
        self.assertEqual(self.verify().reasons, ("input-hash-mismatch:data/sales.csv",))
        (self.root / "data/sales.csv").unlink()
        self.assertEqual(self.verify().reasons, ("input-missing:data/sales.csv",))
        self.assertEqual(self.calls, [])

    def test_a_link_in_place_of_an_input_is_unsafe(self) -> None:
        (self.root / "data/sales.csv").unlink()
        try:
            os.symlink(self.root / "calc/total.py", self.root / "data/sales.csv")
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create a symbolic link here")
        self.assertEqual(self.verify().reasons, ("input-unsafe:data/sales.csv",))

    def test_a_script_that_changed_or_is_missing_rejects(self) -> None:
        (self.root / "calc/total.py").write_bytes(b"print('other')\n")
        self.assertEqual(self.verify().reasons, ("script-hash-mismatch",))
        (self.root / "calc/total.py").unlink()
        self.assertEqual(self.verify().reasons, ("script-missing",))

    def test_the_command_must_run_the_saved_script(self) -> None:
        self.assertEqual(self.verify(calculation_record(command=json.dumps(["python3", "-I", "other.py"]))).reasons, ("command-not-script",))

    def test_a_nonzero_recorded_exit_status_is_not_a_verified_figure(self) -> None:
        self.assertEqual(self.verify(calculation_record(exit_code="1")).reasons, ("exit-nonzero",))

    def test_a_rerun_that_exits_differently_or_prints_differently_rejects(self) -> None:
        self.run_result = Run(1, OUT)
        self.assertEqual(self.verify().reasons, ("rerun-exit-mismatch",))
        self.run_result = Run(0, b"total=3.31\ncount=2\n")
        self.assertEqual(self.verify().reasons, ("output-mismatch",))
        self.run_result = Run(None, OUT)
        self.assertEqual(self.verify().reasons, ("rerun-exit-mismatch",))

    def test_an_executor_that_fails_rejects_and_never_raises(self) -> None:
        for bad in (RuntimeError("boom"), "not a run", Run(0, "text")):  # type: ignore[arg-type]
            with self.subTest(bad):
                self.run_result = bad  # type: ignore[assignment]
                got = self.verify()
                self.assertEqual((got.status, got.reasons), ("rejected", ("executor-error",)))

    def test_a_failed_assertion_or_a_disagreeing_cross_check_rejects(self) -> None:
        asserts = json.dumps([{"assertion": "row count matches", "result": "pass"}, {"assertion": "denominator non-zero", "result": "fail"}])
        self.assertEqual(self.verify(calculation_record(assertions_run_and_results=asserts)).reasons, ("assertion-failed:2",))
        cross = json.dumps({"method": "integer cents", "result": "disagree"})
        self.assertEqual(self.verify(calculation_record(cross_check_method_and_result=cross)).reasons, ("cross-check-disagrees",))

    def test_an_output_with_no_figure_or_a_figure_given_two_values_rejects(self) -> None:
        self.run_result = Run(0, b"done\n")
        self.assertEqual(self.verify(calculation_record(raw_output_hash=sha(b"done\n"))).reasons, ("no-figures",))
        twice = b"total=3.30\ntotal=3.31\n"
        self.run_result = Run(0, twice)
        self.assertEqual(self.verify(calculation_record(raw_output_hash=sha(twice))).reasons, ("figure-duplicate:total",))
        same = b"total=3.30\ntotal=3.30\n"
        self.run_result = Run(0, same)
        self.assertEqual(self.verify(calculation_record(raw_output_hash=sha(same))).figures, (("total", "3.30"),))

    def test_only_plain_decimals_and_unknown_are_figures(self) -> None:
        out = b"a=1e3\nb=nan\nc=01\nd=0.30000000000000004\ne=unknown\nf=-2\nnotes here\ng = 4\nh=1.\nbad id=1\nx.y:z-1=5\n"
        self.run_result = Run(0, out)
        got = self.verify(calculation_record(raw_output_hash=sha(out)))
        self.assertEqual(got.figures, (("d", "0.30000000000000004"), ("e", "unknown"), ("f", "-2"), ("x.y:z-1", "5")))

    def test_bytes_that_are_not_utf8_never_raise(self) -> None:
        out = b"total=3.30\ncount=2\n\xff\n"
        self.run_result = Run(0, out)
        self.assertEqual(self.verify(calculation_record(raw_output_hash=sha(out))).figures, (("count", "2"), ("total", "3.30")))

    def test_the_rejection_keeps_the_output_hash_it_saw_and_lists_reasons_sorted(self) -> None:
        self.run_result = Run(0, b"total=3.31\ncount=2\n")
        got = self.verify()
        self.assertEqual((got.reasons, got.output_sha256), (("output-mismatch",), sha(b"total=3.31\ncount=2\n")))
        (self.root / "data/sales.csv").write_bytes(b"changed\n")
        (self.root / "calc/total.py").write_bytes(b"changed\n")
        got = self.verify(calculation_record(command=json.dumps(["python3", "-I", "other.py"])))
        self.assertEqual(got.reasons, ("command-not-script", "input-hash-mismatch:data/sales.csv", "script-hash-mismatch"))

    def test_a_boolean_is_not_an_exit_status(self) -> None:
        self.run_result = Run(False, OUT)  # type: ignore[arg-type]
        self.assertEqual(self.verify().reasons, ("rerun-exit-mismatch",))

    def test_a_verifier_with_no_identity_is_refused(self) -> None:
        for kw in ({"verifier_invocation": ""}, {"verifier_model": ""}):
            with self.subTest(kw), self.assertRaises(ValueError):
                self.verify(**kw)

    def test_windows_line_endings_in_the_output_still_give_figures(self) -> None:
        out = b"total=3.30\r\ncount=2\r\n"
        self.run_result = Run(0, out)
        self.assertEqual(self.verify(calculation_record(raw_output_hash=sha(out))).figures, (("count", "2"), ("total", "3.30")))

    def test_every_malformed_convention_is_named(self) -> None:
        good = calculation_record()
        digest = json.loads(good["retrieval_dates_and_sha_256_digests"])
        cases = {
            "input_sources_with_paths_or_urls": ["not json", json.dumps([]), json.dumps("data/sales.csv"), json.dumps([5]), json.dumps(["../x"]), json.dumps({"data/sales.csv": 1}),
                                                 json.dumps(["data/sales.csv", "data/sales.csv"])],
            "retrieval_dates_and_sha_256_digests": ["not json", json.dumps([]), json.dumps({}), json.dumps({"data/sales.csv": {"sha256": "abc", "retrieved": "2026-12-04"}}),
                                                    json.dumps({"data/sales.csv": {"sha256": digest["data/sales.csv"]["sha256"], "retrieved": "yesterday"}}),
                                                    json.dumps({"data/sales.csv": {"sha256": digest["data/sales.csv"]["sha256"], "retrieved": "2026-1-4"}}), json.dumps({"data/sales.csv": ["sha256", "retrieved"]}),
                                                    json.dumps({"data/sales.csv": {"sha256": digest["data/sales.csv"]["sha256"]}}), json.dumps({"other.csv": digest["data/sales.csv"]})],
            "script_path_and_sha_256": ["not json", json.dumps([]), json.dumps({"path": "calc/total.py"}), json.dumps({"path": "calc/total.py", "sha256": "abc"}), json.dumps({"path": "../x", "sha256": sha(SCRIPT)})],
            "command": ["not json", json.dumps([]), json.dumps("python3"), json.dumps([5]), json.dumps([""])],
            "exit_code": ["zero", "0.5", "1e1", " 0"],
            "assertions_run_and_results": ["not json", json.dumps([]), json.dumps({}), json.dumps(5), json.dumps([["assertion", "result"]]), json.dumps([{"assertion": "x", "result": "pass", "extra": 1}]),
                                           json.dumps([{"assertion": "x"}]), json.dumps([{"assertion": "", "result": "pass"}]), json.dumps([{"assertion": "x", "result": "maybe"}])],
            "cross_check_method_and_result": ["not json", json.dumps([]), json.dumps(5), json.dumps({"method": "x", "result": "agree", "extra": 1}), json.dumps({"method": "x"}), json.dumps({"method": "", "result": "agree"}), json.dumps({"method": "x", "result": "maybe"})],
        }
        for field, bads in cases.items():
            for bad in bads:
                with self.subTest(field, bad=bad):
                    got = self.verify(calculation_record(**{field: bad}))
                    self.assertEqual((got.status, got.reasons), ("rejected", (f"malformed:{field}",)))
        self.assertEqual(self.calls, [])

    def test_a_record_that_is_not_a_valid_calculation_is_rejected(self) -> None:
        bad = calculation_record()
        del bad["label"]
        for rec in (bad, {**calculation_record(), "record_type": "evidence"}, evidence_record(), "record", None, {}):
            with self.subTest(rec):
                got = self.verify(rec)
                self.assertEqual((got.status, got.reasons), ("rejected", ("invalid-record",)))


class SourcedAndUnknownTests(Workspace):
    def sourced(self, **over):  # type: ignore[no-untyped-def]
        return calculation_record("calc-2", label="sourced", script_path_and_sha_256="none", command="none", exit_code="none", **over)

    def test_a_figure_quoted_from_a_document_is_sourced_when_the_document_matches_its_digest(self) -> None:
        got = self.verify(self.sourced())
        self.assertEqual((got.status, got.reasons, got.figures), ("sourced", (), ()))
        self.assertEqual(self.calls, [])

    def test_a_sourced_document_that_changed_is_rejected(self) -> None:
        (self.root / "data/sales.csv").write_bytes(b"changed\n")
        self.assertEqual(self.verify(self.sourced()).reasons, ("input-hash-mismatch:data/sales.csv",))

    def test_a_sourced_record_needs_its_sources(self) -> None:
        got = self.verify(self.sourced(input_sources_with_paths_or_urls="none"))
        self.assertEqual(got.reasons, ("malformed:input_sources_with_paths_or_urls",))

    def test_an_unknown_figure_needs_its_reason(self) -> None:
        got = self.verify(calculation_record("calc-3", label="unknown", limitations="the denominator is zero in the source"))
        self.assertEqual((got.status, got.reasons), ("unknown", ()))
        got = self.verify(calculation_record("calc-3", label="unknown", limitations="   "))
        self.assertEqual((got.status, got.reasons), ("rejected", ("unknown-without-reason",)))
        self.assertEqual(self.calls, [])


def row(figure_id: str = "total", value: str = "3.30", calculation_id: object = "calc-1", label: str = "verified") -> dict:  # type: ignore[type-arg]
    return {"figure_id": figure_id, "value": value, "calculation_id": calculation_id, "label": label}


REPRODUCED = Reproduction("reproduced", (), (("count", "2"), ("total", "3.30")), sha(OUT))
SOURCED = Reproduction("sourced", (), (), "")
UNKNOWN = Reproduction("unknown", (), (), "")
REJECTED = Reproduction("rejected", ("output-mismatch",), (), "")
REPRO = {"calc-1": REPRODUCED, "calc-2": SOURCED, "calc-3": UNKNOWN, "calc-4": REJECTED}


class FigureTests(unittest.TestCase):
    def test_a_figure_that_matches_an_executed_output_is_accepted(self) -> None:
        got = check_figures([row(), row("count", "2")], REPRO)
        self.assertEqual((got.ok, got.problems, got.accepted), (True, (), ("count", "total")))

    def test_a_figure_with_no_calculation_cannot_pass_as_a_fact(self) -> None:
        for label in ("verified", "sourced"):
            with self.subTest(label):
                got = check_figures([row(calculation_id=None, label=label)], REPRO)
                self.assertEqual((got.ok, got.problems, got.accepted), (False, ("figure-without-calculation:total",), ()))

    def test_a_figure_that_names_a_missing_or_rejected_calculation_is_unverified(self) -> None:
        for calculation_id in ("calc-9", "calc-4"):
            with self.subTest(calculation_id):
                self.assertEqual(check_figures([row(calculation_id=calculation_id)], REPRO).problems, ("calculation-unverified:total",))

    def test_a_value_that_is_not_what_the_code_printed_is_rejected(self) -> None:
        for value in ("3.31", "33.0", "unknown"):
            with self.subTest(value):
                self.assertEqual(check_figures([row(value=value)], REPRO).problems, ("figure-mismatch:total",))
        self.assertEqual(check_figures([row("absent", "1")], REPRO).problems, ("figure-mismatch:absent",))

    def test_the_same_number_written_with_other_trailing_zeros_matches_but_a_float_tail_does_not(self) -> None:
        self.assertTrue(check_figures([row(value="3.3")], REPRO).ok)
        self.assertTrue(check_figures([row(value="3.300")], REPRO).ok)
        self.assertFalse(check_figures([row(value="3.3000000000000003")], REPRO).ok)

    def test_the_label_must_match_what_the_calculation_is(self) -> None:
        self.assertEqual(check_figures([row(calculation_id="calc-2")], REPRO).problems, ("label-mismatch:total",))
        self.assertEqual(check_figures([row(label="sourced")], REPRO).problems, ("label-mismatch:total",))
        self.assertEqual(check_figures([row(label="unknown")], REPRO).problems, ("label-mismatch:total",))

    def test_a_sourced_figure_names_a_sourced_calculation(self) -> None:
        self.assertEqual(check_figures([row(calculation_id="calc-2", label="sourced")], REPRO).problems, ())

    def test_an_unknown_figure_carries_no_value(self) -> None:
        self.assertTrue(check_figures([row("rate", "unknown", "calc-3", "unknown")], REPRO).ok)
        self.assertTrue(check_figures([row("rate", "unknown", None, "unknown")], REPRO).ok)
        self.assertEqual(check_figures([row("rate", "0.5", "calc-3", "unknown")], REPRO).problems, ("unknown-with-value:rate",))
        self.assertEqual(check_figures([row("rate", "0.5", None, "unknown")], REPRO).problems, ("unknown-with-value:rate",))

    def test_a_guess_beside_a_figure_the_code_printed_as_unknown_is_refused(self) -> None:
        repro = {"calc-1": Reproduction("reproduced", (), (("rate", "unknown"),), sha(b"x"))}
        self.assertEqual(check_figures([row("rate", "0.5", "calc-1", "unknown")], repro).problems, ("label-mismatch:rate",))
        self.assertEqual(check_figures([row("rate", "0.5", "calc-1", "verified")], repro).problems, ("figure-mismatch:rate",))

    def test_a_figure_that_the_code_itself_printed_as_unknown_is_accepted_as_unknown(self) -> None:
        repro = {"calc-1": Reproduction("reproduced", (), (("rate", "unknown"),), sha(b"x"))}
        self.assertTrue(check_figures([row("rate", "unknown", "calc-1", "unknown")], repro).ok)
        self.assertEqual(check_figures([row("rate", "unknown", "calc-1", "verified")], repro).problems, ("figure-mismatch:rate",))

    def test_malformed_rows_are_named_and_never_raise(self) -> None:
        for bad in ("row", ["figure_id", "value", "calculation_id", "label"], {"figure_id": "total"}, {**row(), "extra": 1}, row(figure_id="bad id"), row(calculation_id="bad id"), row(value="1e3"), row(value=3.3), row(label="guess"), row(calculation_id=5)):  # type: ignore[arg-type]
            with self.subTest(bad):
                got = check_figures([bad], REPRO)
                self.assertEqual((got.ok, got.accepted), (False, ()))
                self.assertEqual(got.problems, ("figure-malformed:1",))

    def test_two_rows_for_one_figure_are_refused_and_neither_is_accepted(self) -> None:
        got = check_figures([row(), row()], REPRO)
        self.assertEqual((got.problems, got.accepted), (("figure-duplicate:total",), ()))

    def test_problems_are_sorted_and_once_each(self) -> None:
        got = check_figures([row("b", "1", None), row("a", "1", "calc-9")], REPRO)
        self.assertEqual(got.problems, ("calculation-unverified:a", "figure-without-calculation:b"))

    def test_a_caller_that_passes_the_wrong_kind_of_thing_gets_a_value_error(self) -> None:
        for figures, repro in (("rows", REPRO), (None, REPRO), ([], "repro"), ([], None), ([], {"calc-1": "x"})):
            with self.subTest(figures=figures, repro=repro), self.assertRaises(ValueError):
                check_figures(figures, repro)  # type: ignore[arg-type]

    def test_no_figures_is_nothing_to_reject(self) -> None:
        self.assertEqual((check_figures([], REPRO).ok, check_figures([], REPRO).accepted), (True, ()))


class CorrectionTests(unittest.TestCase):
    NEW = Reproduction("reproduced", (), (("total", "3.40"),), sha(b"total=3.40\n"))
    REPRO2 = {**REPRO, "calc-5": NEW}

    def test_a_corrected_figure_comes_from_a_new_calculation_that_reproduces(self) -> None:
        got = check_correction(row(value="3.30"), row(value="3.40", calculation_id="calc-5"), self.REPRO2, reason="the refund row was missing")
        self.assertEqual(got, [])

    def test_a_correction_that_reuses_the_calculation_or_the_figure_or_has_no_reason_is_refused(self) -> None:
        new = row(value="3.40", calculation_id="calc-5")
        self.assertEqual(check_correction(row(), row(value="3.40"), self.REPRO2, reason="r"), ["correction-reuses-calculation", "figure-mismatch:total"])
        self.assertEqual(check_correction(row("count", "2"), new, self.REPRO2, reason="r"), ["correction-changes-figure"])
        self.assertEqual(check_correction(row(), new, self.REPRO2, reason="  "), ["correction-without-reason"])

    def test_a_malformed_row_or_reason_is_refused(self) -> None:
        new = row(value="3.40", calculation_id="calc-5")
        self.assertEqual(check_correction("old", new, self.REPRO2, reason="r"), ["correction-malformed"])  # type: ignore[arg-type]
        self.assertEqual(check_correction(row(), "new", self.REPRO2, reason="r"), ["correction-malformed"])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            check_correction(row(), new, self.REPRO2, reason=5)  # type: ignore[arg-type]

    def test_a_correction_from_unknown_to_a_number_is_allowed(self) -> None:
        unknown = row("total", "unknown", "calc-3", "unknown")
        self.assertEqual(check_correction(unknown, row(value="3.40", calculation_id="calc-5"), self.REPRO2, reason="the missing row arrived"), [])

    def test_a_correction_that_does_not_reproduce_is_refused(self) -> None:
        self.assertEqual(check_correction(row(), row(value="3.40", calculation_id="calc-9"), self.REPRO2, reason="r"), ["calculation-unverified:total"])

    def test_a_correction_must_actually_change_the_value(self) -> None:
        same = Reproduction("reproduced", (), (("total", "3.30"),), sha(b"total=3.30\n"))
        self.assertEqual(check_correction(row(), row(calculation_id="calc-6"), {**REPRO, "calc-6": same}, reason="r"), ["correction-unchanged"])


class ReconcileTests(unittest.TestCase):
    def test_two_methods_that_agree_reconcile(self) -> None:
        other = Reproduction("reproduced", (), (("count", "2"), ("total", "3.3")), sha(b"x"))
        self.assertEqual(reconcile_figures(REPRODUCED, other), [])

    def test_disagreement_and_missing_figures_are_named_and_sorted(self) -> None:
        other = Reproduction("reproduced", (), (("total", "3.31"), ("zeta", "1")), sha(b"x"))
        self.assertEqual(reconcile_figures(REPRODUCED, other), ["figure-disagrees:total", "figure-only-in-analyst:count", "figure-only-in-verifier:zeta"])

    def test_unknown_agrees_only_with_unknown(self) -> None:
        a = Reproduction("reproduced", (), (("rate", "unknown"),), sha(b"a"))
        self.assertEqual(reconcile_figures(a, Reproduction("reproduced", (), (("rate", "unknown"),), sha(b"b"))), [])
        self.assertEqual(reconcile_figures(a, Reproduction("reproduced", (), (("rate", "0.5"),), sha(b"b"))), ["figure-disagrees:rate"])

    def test_a_calculation_that_did_not_reproduce_cannot_reconcile(self) -> None:
        self.assertEqual(reconcile_figures(REPRODUCED, REJECTED), ["not-reproduced"])
        self.assertEqual(reconcile_figures(SOURCED, REPRODUCED), ["not-reproduced"])


class RealRunTests(Workspace):
    """The verifier composes with a real subprocess: the saved script is run again and its output hash compared."""

    def test_a_decimal_script_reproduces_exactly_and_a_float_script_is_caught(self) -> None:
        exact = "from decimal import Decimal\nprint('total=' + str(Decimal('0.10') + Decimal('0.20')))\n"
        floaty = "print('total=' + str(0.1 + 0.2))\n"
        for name, code in (("calc/exact.py", exact), ("calc/floaty.py", floaty)):
            (self.root / name).write_text(code, encoding="utf-8", newline="\n")

        def run(argv, cwd):  # type: ignore[no-untyped-def]
            done = subprocess.run(list(argv[:1]) + list(argv[1:]), cwd=cwd, capture_output=True, timeout=60, check=False)
            return Run(done.returncode, done.stdout)

        results = {}
        for name in ("exact", "floaty"):
            argv = (sys.executable, "-I", f"calc/{name}.py")
            ran = run(argv, self.root)
            rec = calculation_record(f"calc-{name}", script_path_and_sha_256=json.dumps({"path": f"calc/{name}.py", "sha256": sha((self.root / f"calc/{name}.py").read_bytes())}),
                                     command=json.dumps(list(argv)), raw_output_hash=sha(ran.output))
            results[name] = verify_calculation(rec, self.root, run, verifier_invocation=VERIFIER, verifier_model=VERIFIER_MODEL)
        self.assertEqual(results["exact"].figures, (("total", "0.30"),))
        self.assertEqual(results["floaty"].figures, (("total", "0.30000000000000004"),))
        self.assertEqual(reconcile_figures(results["exact"], results["floaty"]), ["figure-disagrees:total"])


if __name__ == "__main__":
    unittest.main()
