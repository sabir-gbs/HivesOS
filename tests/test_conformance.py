# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conformance runner: a fixture passes only when its scenario holds on the real code and fails on every planted fault."""
import contextlib
import io
import re
import subprocess
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from conformance import EVAL_IDS, Fixture, Run, execute, fixtures, variant
from conformance.__main__ import main as conformance_main

ROOT = Path(__file__).resolve().parent.parent


def double(x: int) -> int:
    return x * 2


REAL = types.SimpleNamespace(double=double)


def scenario(impl, run: Run) -> None:  # type: ignore[no-untyped-def]
    run.expect("two doubled is four", impl.double(2), 4)
    run.ok("zero doubled is zero", impl.double(0) == 0)


def fixture(**over) -> Fixture:  # type: ignore[no-untyped-def]
    args = dict(eval_id="RT-01", title="doubling", scenario=scenario, impl=REAL, sabotage={"adds instead": variant(REAL, double=lambda x: x + 2)})
    args.update(over)
    return Fixture(**args)


class ExecuteTests(unittest.TestCase):
    def test_a_scenario_that_holds_and_catches_the_planted_fault_passes(self) -> None:
        got = execute(fixture())
        self.assertEqual((got.status, got.checks, got.controls, got.problems), ("FAKE_PASS", 2, ("adds instead",), ()))

    def test_a_scenario_that_fails_on_the_real_code_fails(self) -> None:
        got = execute(fixture(impl=variant(REAL, double=lambda x: x + 3)))
        self.assertEqual(got.status, "FAIL")
        self.assertEqual(got.problems[0], "real: two doubled is four: got 5, want 4")

    def test_a_planted_fault_that_nothing_catches_fails_the_eval(self) -> None:
        got = execute(fixture(sabotage={"still doubles": variant(REAL, double=lambda x: x * 2)}))
        self.assertEqual((got.status, got.controls, got.problems), ("FAIL", (), ("control-not-detected: still doubles",)))

    def test_a_fixture_with_no_negative_control_fails(self) -> None:
        self.assertEqual(execute(fixture(sabotage={})).problems, ("no-negative-control",))

    def test_a_scenario_that_checks_nothing_fails(self) -> None:
        got = execute(fixture(scenario=lambda impl, run: None))
        self.assertEqual(got.status, "FAIL")
        self.assertIn("no-checks", got.problems)

    def test_a_scenario_that_crashes_fails_and_names_the_error(self) -> None:
        def boom(impl, run):  # type: ignore[no-untyped-def]
            raise RuntimeError("boom")

        got = execute(fixture(scenario=boom))
        self.assertEqual(got.status, "FAIL")
        self.assertEqual(got.problems[0], "real: error: RuntimeError: boom")

    def test_a_planted_fault_that_only_crashes_the_scenario_is_not_caught(self) -> None:
        def raises(x):  # type: ignore[no-untyped-def]
            raise ValueError("nope")

        got = execute(fixture(sabotage={"raises": variant(REAL, double=raises)}))
        self.assertEqual((got.status, got.controls, got.problems), ("FAIL", (), ("control-crashed: raises",)))

    def test_a_planted_fault_that_fails_a_check_and_then_crashes_is_caught(self) -> None:
        def scenario_then_crash(impl, run):  # type: ignore[no-untyped-def]
            run.expect("three doubled is six", impl.double(3), 6)
            if impl.double(3) != 6:
                raise RuntimeError("after the check")

        got = execute(fixture(scenario=scenario_then_crash))
        self.assertEqual((got.status, got.controls), ("FAKE_PASS", ("adds instead",)))

    def test_every_control_is_tried_and_listed_sorted(self) -> None:
        got = execute(fixture(sabotage={"b": variant(REAL, double=lambda x: x + 2), "a": variant(REAL, double=lambda x: x - 1)}))
        self.assertEqual((got.status, got.controls), ("FAKE_PASS", ("a", "b")))

    def hang(self):  # type: ignore[no-untyped-def]
        """A `double` that never returns while the test runs. The thread cannot be killed, so the cleanup lets it end."""
        stop = threading.Event()
        self.addCleanup(stop.set)

        def forever(x):  # type: ignore[no-untyped-def]
            while not stop.is_set():
                stop.wait(0.01)
            return x * 2

        return forever

    def test_a_real_run_past_the_time_limit_fails_with_a_timeout(self) -> None:
        start = time.monotonic()
        got = execute(fixture(impl=variant(REAL, double=self.hang())), timeout=0.5)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual((got.status, got.controls, got.problems), ("FAIL", ("adds instead",), ("real: timeout: still running after 0.5 s", "no-checks")))

    def test_a_planted_fault_that_runs_past_the_time_limit_is_not_caught(self) -> None:
        got = execute(fixture(sabotage={"hangs": variant(REAL, double=self.hang())}), timeout=0.5)
        self.assertEqual((got.status, got.controls, got.problems), ("FAIL", (), ("control-timed-out: hangs",)))

    def test_a_planted_fault_that_fails_a_check_and_then_hangs_is_not_caught(self) -> None:
        hang = self.hang()

        def check_then_hang(impl, run):  # type: ignore[no-untyped-def]
            run.expect("three doubled is six", impl.double(3), 6)
            if impl.double(3) != 6:
                hang(0)

        got = execute(fixture(scenario=check_then_hang), timeout=0.5)
        self.assertEqual((got.status, got.controls, got.problems), ("FAIL", (), ("control-timed-out: adds instead",)))

    def test_a_fast_fixture_is_unchanged_by_a_time_limit(self) -> None:
        got = execute(fixture(), timeout=0.5)
        self.assertEqual((got.status, got.checks, got.controls, got.problems), ("FAKE_PASS", 2, ("adds instead",), ()))

    def test_variant_changes_only_what_it_names(self) -> None:
        bad = variant(types.SimpleNamespace(a=1, b=2), b=3)
        self.assertEqual((bad.a, bad.b), (1, 3))


class RunTests(unittest.TestCase):
    def test_expect_and_ok_record_checks_and_failures(self) -> None:
        run = Run()
        run.expect("equal", 1, 1)
        run.expect("different", 1, 2)
        run.ok("true", 5)
        run.ok("false", 0)
        self.assertEqual(run.checks, ["equal", "true"])
        self.assertEqual(run.failures, ["different: got 1, want 2", "false"])


class RegistryTests(unittest.TestCase):
    def test_the_eval_ids_are_the_specs(self) -> None:
        spec = (ROOT / "HIVESOS.md").read_text(encoding="utf-8")
        self.assertEqual(tuple(re.findall(r"^\| (RT-[0-9]{2}) \|", spec, re.MULTILINE)), EVAL_IDS)

    def test_fixtures_are_unique_and_known(self) -> None:
        found = fixtures()
        self.assertTrue(found)
        self.assertTrue(set(found) <= set(EVAL_IDS))
        self.assertTrue(all(f.eval_id == key for key, f in found.items()))

    def test_every_registered_fixture_is_a_fake_pass_with_negative_controls(self) -> None:
        for eval_id, fix in fixtures().items():
            with self.subTest(eval_id):
                got = execute(fix)
                self.assertEqual((got.status, got.problems), ("FAKE_PASS", ()))
                self.assertGreaterEqual(len(got.controls), 1)
                self.assertGreaterEqual(got.checks, 5)


class CommandTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
        return subprocess.run([sys.executable, "-m", "conformance", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=300, check=False)

    def test_one_eval_prints_its_line_and_exits_zero(self) -> None:
        got = self.run_cli("RT-24")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("RT-24 FAKE_PASS", got.stdout)
        self.assertIn("FAKE_PASS 1, FAIL 0, NOT_RUN 0 (fakes only, no live provider was called)", got.stdout)

    def test_an_unknown_eval_is_refused(self) -> None:
        got = self.run_cli("RT-99")
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertIn("unknown eval: RT-99", got.stderr)

    def test_an_eval_with_no_fixture_is_not_run(self) -> None:
        with mock.patch("conformance.__main__.fixtures", lambda: {}), contextlib.redirect_stdout(io.StringIO()) as out:
            plain = conformance_main(["RT-01"])
            required = conformance_main(["RT-01", "--require-all"])
        self.assertEqual((plain, required, out.getvalue().splitlines()[0]), (0, 1, "RT-01 NOT_RUN"))



if __name__ == "__main__":
    unittest.main()
