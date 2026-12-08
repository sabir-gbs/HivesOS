# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conformance runner: a fixture passes only when its scenario holds on the real code and fails on every planted fault."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from conformance import EVAL_IDS, Fixture, Result, Run, execute, fixtures, report, variant
from conformance.__main__ import main as conformance_main
from hivesos.isolation import _is_link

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

    def test_a_scenario_that_exits_is_a_crash_and_the_run_goes_on(self) -> None:
        def leaves(impl, run):  # type: ignore[no-untyped-def]
            sys.exit(0)

        got = execute(fixture(scenario=leaves))
        self.assertEqual((got.status, got.problems[0]), ("FAIL", "real: error: SystemExit"))
        self.assertIn("control-crashed: adds instead", got.problems)

    def test_a_crash_whose_message_cannot_be_read_is_still_a_failure(self) -> None:
        class Mute(Exception):
            def __str__(self) -> str:
                raise RuntimeError("no message")

        def mute(impl, run):  # type: ignore[no-untyped-def]
            scenario(impl, run)
            if impl is REAL:
                raise Mute

        with mock.patch("threading.excepthook") as traceback:  # nothing escapes the scenario thread, so no traceback is printed
            got = execute(fixture(scenario=mute))
        traceback.assert_not_called()
        self.assertEqual((got.status, got.problems), ("FAIL", ("real: error: Mute: (unreadable message)",)))

    def test_a_check_label_never_reads_as_a_crash_or_a_timeout(self) -> None:
        def labels(impl, run):  # type: ignore[no-untyped-def]
            run.ok("held", True)
            run.ok("timeout: honoured", impl.double(1) == 2)
            run.expect("error: reported", impl.double(2), 4)

        fix = fixture(scenario=labels, impl=variant(REAL, double=lambda x: x + 3))
        self.assertEqual(report.entry(fix, execute(fix))["problems"], ["real: check-failed", "real: check-failed"])

    def stalled(self):  # type: ignore[no-untyped-def]
        """A text method that does not return until the test ends."""
        release = threading.Event()
        self.addCleanup(release.set)

        def wait(_) -> str:  # type: ignore[no-untyped-def]
            release.wait()
            return "late"

        return wait

    def test_a_failed_check_is_kept_when_its_values_never_format(self) -> None:
        value = type("Slow", (), {"__repr__": self.stalled()})()

        def slow(impl, run):  # type: ignore[no-untyped-def]
            run.expect("values differ", value, None)

        got = execute(fixture(scenario=slow, sabotage={}), timeout=0.5)
        self.assertEqual((got.status, got.problems), ("FAIL", ("real: values differ", "real: timeout: still running after 0.5 s")))

    def test_a_crash_is_kept_when_its_message_never_returns(self) -> None:
        error = type("Stuck", (Exception,), {"__str__": self.stalled()})

        def stuck(impl, run):  # type: ignore[no-untyped-def]
            raise error

        got = execute(fixture(scenario=stuck, sabotage={}), timeout=0.5)
        self.assertEqual((got.status, got.problems),
                         ("FAIL", ("real: error: Stuck: (unreadable message)", "real: timeout: still running after 0.5 s")))

    def test_a_crash_that_hides_its_class_name_is_still_a_failure(self) -> None:
        class Hidden(type):  # properties, so type.__getattribute__ would run them too
            @property
            def __name__(cls) -> str:
                raise RuntimeError("no name")

            @property
            def __mro__(cls) -> tuple:  # type: ignore[type-arg]
                raise RuntimeError("no bases")

        class Nameless(Exception, metaclass=Hidden):
            pass

        def crashes(impl, run):  # type: ignore[no-untyped-def]
            scenario(impl, run)
            if impl is REAL:
                raise Nameless

        with mock.patch("threading.excepthook") as traceback:
            got = execute(fixture(scenario=crashes))
        traceback.assert_not_called()
        self.assertEqual((got.status, got.problems), ("FAIL", ("real: error: Nameless: ",)))
        self.assertEqual(report.error_kind(Nameless()), "Exception")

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

    def test_a_real_run_past_the_time_limit_is_not_run(self) -> None:
        start = time.monotonic()
        got = execute(fixture(impl=variant(REAL, double=self.hang())), timeout=0.5)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual((got.status, got.controls, got.problems), ("NOT_RUN", (), ("real: timeout: still running after 0.5 s",)))

    def test_a_planted_fault_that_runs_past_the_time_limit_is_not_run(self) -> None:
        got = execute(fixture(sabotage={"hangs": variant(REAL, double=self.hang())}), timeout=0.5)
        self.assertEqual((got.status, got.controls, got.problems), ("NOT_RUN", (), ("control-timed-out: hangs",)))

    def test_a_planted_fault_that_fails_a_check_and_then_hangs_is_not_run(self) -> None:
        hang = self.hang()

        def check_then_hang(impl, run):  # type: ignore[no-untyped-def]
            run.expect("three doubled is six", impl.double(3), 6)
            if impl.double(3) != 6:
                hang(0)

        got = execute(fixture(scenario=check_then_hang), timeout=0.5)
        self.assertEqual((got.status, got.controls, got.problems), ("NOT_RUN", (), ("control-timed-out: adds instead",)))

    def test_a_real_run_that_fails_a_check_and_then_hangs_fails(self) -> None:
        hang = self.hang()

        def fail_then_hang(impl, run):  # type: ignore[no-untyped-def]
            run.expect("three doubled is seven", impl.double(3), 7)
            hang(0)

        got = execute(fixture(scenario=fail_then_hang), timeout=0.5)
        self.assertEqual((got.status, got.controls, got.problems),
                         ("FAIL", (), ("real: three doubled is seven: got 6, want 7", "real: timeout: still running after 0.5 s")))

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
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(scratch))  # code under test runs in this process: a relative write must not land in the repository
        for eval_id, fix in fixtures().items():
            with self.subTest(eval_id):
                got = execute(fix)
                row = report.entry(fix, got)  # a failure prints as its fixed code, never as a value the fixture produced
                self.assertEqual((row["status"], row["problems"]), ("FAKE_PASS", []))
                self.assertGreaterEqual(len(got.controls), 1)
                self.assertGreaterEqual(got.checks, 5)


    def test_rt27_gives_its_children_only_a_synthetic_environment(self) -> None:
        self.enterContext(contextlib.chdir(self.enterContext(tempfile.TemporaryDirectory())))  # code under test runs in this process
        fix, seen = fixtures()["RT-27"], []

        def record(base):  # type: ignore[no-untyped-def]
            seen.append(set(base))
            return fix.impl.child_env(base)

        with mock.patch.dict(os.environ, {"HIVESOS_LIVE_ONLY": "x"}):
            got = execute(Fixture(fix.eval_id, fix.title, fix.scenario, variant(fix.impl, child_env=record), {}))
        self.assertEqual(got.problems, ("no-negative-control",))
        self.assertNotIn("HIVESOS_LIVE_ONLY", seen[0])

    def test_rt21_gives_its_children_no_ambient_environment(self) -> None:
        from conformance.audit import _python

        program = "import os; print('ambient' if 'HIVESOS_LIVE_ONLY' in os.environ else 'clean')"
        with mock.patch.dict(os.environ, {"HIVESOS_LIVE_ONLY": "x"}), tempfile.TemporaryDirectory() as tmp:
            got = _python([sys.executable, "-I", "-c", program], tmp)
        self.assertEqual(got.output.split(), [b"clean"])


def copy_checkout(dest: Path, source: Path = ROOT) -> Path:
    """A copy of the repository without git data, ignored directories, bytecode, links or junctions, so a relative write by a command under test lands
    in the copy. An absolute path can still reach the repository: this is not a sandbox."""
    def ignored(directory: str, names: list) -> list:  # type: ignore[type-arg]
        with os.scandir(directory) as entries:
            linked = {e.name for e in entries if _is_link(e)}
        return [n for n in names if n in report.SKIP_TOP or n in report.SKIP_ANY or n.endswith(".pyc") or n in linked]

    shutil.copytree(source, dest, ignore=ignored)
    return dest


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.checkout = copy_checkout(Path(scratch.name, "checkout"))

    def setUp(self) -> None:
        confined = mock.patch("conformance.__main__.ROOT", self.checkout)  # in-process runs judge and hash the scratch copy, never the repository
        confined.start()
        self.addCleanup(confined.stop)
        self.enterContext(contextlib.chdir(self.checkout))  # and a relative write by code under test lands in the copy

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
        # -E and -S: no inherited PYTHON* setting or site path can import another checkout's package in place of the scratch copy
        return subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "conformance", *args], cwd=self.checkout, capture_output=True, text=True,
                              encoding="utf-8", timeout=300, check=False)

    def test_the_scratch_copy_takes_no_private_directory_link_or_junction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "source")
            for name in (".hivesos-private", "sessions", "junction"):
                (source / name).mkdir(parents=True)
                (source / name / "marker").write_bytes(b"x")
            (source / "kept.py").write_bytes(b"pass\n")
            with mock.patch(f"{__name__}._is_link", lambda entry: entry.name == "junction"):
                copy_checkout(Path(tmp, "copy"), source)
            self.assertEqual([p.name for p in Path(tmp, "copy").iterdir()], ["kept.py"])

    def test_cli_runs_are_confined_to_the_scratch_checkout(self) -> None:
        with mock.patch("subprocess.run") as run:
            self.run_cli("RT-24")
        args, kwargs = run.call_args
        self.assertEqual((kwargs["cwd"], args[0][1:6]), (self.checkout, ["-B", "-E", "-S", "-m", "conformance"]))
        self.assertFalse(Path(kwargs["cwd"]).resolve().is_relative_to(ROOT.resolve()))

    def test_in_process_runs_are_confined_to_the_scratch_checkout(self) -> None:
        import conformance.__main__ as cli
        self.assertEqual((cli.ROOT, Path.cwd().resolve()), (self.checkout, self.checkout.resolve()))
        self.assertFalse(Path(cli.ROOT).resolve().is_relative_to(ROOT.resolve()))

    def test_the_cli_ignores_inherited_python_import_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "conformance.py").write_text("raise SystemExit('wrong checkout')\n", encoding="utf-8", newline="\n")
            with mock.patch.dict(os.environ, {"PYTHONPATH": tmp, "PYTHONSAFEPATH": "1"}):
                got = self.run_cli("RT-24")
        self.assertEqual((got.returncode, got.stderr), (0, ""))
        self.assertIn("RT-24 FAKE_PASS", got.stdout)

    def test_diagnostics_never_forward_an_input_value(self) -> None:
        marker = "private-marker"
        got = self.run_cli("RT-24", "--json", "-", "--json", marker)
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", "unknown-eval\n"))

        def leaves(impl, run):  # type: ignore[no-untyped-def]
            raise SystemExit(marker)

        with mock.patch("conformance.__main__.fixtures", lambda: {"RT-01": fixture(scenario=leaves)}):
            code, out, err = self.in_process("RT-01", "--json", "-")
        row = json.loads(out)["evals"][0]
        self.assertEqual((code, row["status"], row["problems"][0]), (1, "FAIL", "real: scenario-error"))
        self.assertNotIn(marker, out + err)


    def in_process(self, *args: str) -> tuple:  # type: ignore[type-arg]
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = conformance_main(list(args))
        return code, out.getvalue(), err.getvalue()

    def run_script(self, script: str) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
        """The commands' real entry points, in a child with one thing broken or noisy."""
        return subprocess.run([sys.executable, "-B", "-E", "-S", "-c", script], cwd=self.checkout, capture_output=True, text=True, encoding="utf-8",
                              timeout=300, check=False)

    def test_what_code_under_test_prints_never_reaches_the_console(self) -> None:
        got = self.run_script("""
import os, subprocess, sys
from conformance import __main__ as command
run = command.execute
def noisy(fixture):
    print("synthetic-marker", flush=True)
    print("synthetic-marker", file=sys.stderr, flush=True)
    os.write(1, b"synthetic-marker")
    os.write(2, b"synthetic-marker")
    subprocess.run([sys.executable, "-c", "print('synthetic-marker')"], check=True)
    return run(fixture)
command.execute = noisy
sys.argv[1:] = ["RT-24", "--json", "-"]
sys.exit(command.cli())
""")
        self.assertEqual(got.returncode, 0)
        self.assertEqual(json.loads(got.stdout)["evals"][0]["status"], "FAKE_PASS")
        self.assertIn("(fakes only, no live provider was called)", got.stderr)
        self.assertNotIn("synthetic-marker", got.stdout + got.stderr)

    def test_an_unexpected_error_prints_its_kind_only(self) -> None:
        got = self.run_script("""
import sys
from conformance import __main__ as command
def broken(fixture, result):
    raise OSError(2, "gone", "/home/someone/synthetic-marker")
command.report.entry = broken
sys.argv[1:] = ["RT-24"]
sys.exit(command.cli())
""")
        self.assertEqual((got.returncode, got.stderr), (2, "internal-error: FileNotFoundError\n"))
        self.assertNotIn("synthetic-marker", got.stdout)

    def test_an_unexpected_error_in_the_verify_command_prints_its_kind_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "r.json").write_text("{}", encoding="utf-8")
            got = self.run_script(f"""
import sys
from conformance import report
report.verify = None
sys.argv[1:] = [{str(Path(tmp, "r.json"))!r}]
sys.exit(report.cli())
""")
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", "internal-error: TypeError\n"))

    def test_the_verify_command_prints_nothing_the_checkout_said(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "r.json").write_text("{}", encoding="utf-8")
            got = self.run_script(f"""
import os, sys, warnings
from conformance import report
def noisy(*args):
    print("synthetic-marker", flush=True)
    os.write(1, b"synthetic-marker")
    os.write(2, b"synthetic-marker")
    warnings.warn("synthetic-marker")
    raise type("synthetic-marker", (RuntimeError,), {{}})()
report.verify = noisy
sys.argv[1:] = [{str(Path(tmp, "r.json"))!r}]
sys.exit(report.cli())
""")
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", "internal-error: RuntimeError\n"))

    def test_stderr_names_the_sha256_of_the_exact_stdout_bytes(self) -> None:
        got = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "conformance", "RT-24", "--json", "-"], cwd=self.checkout, capture_output=True,
                             timeout=300, check=False)
        self.assertIn(f" file-sha256 {hashlib.sha256(got.stdout).hexdigest()}".encode(), got.stderr)

    def test_a_release_run_and_a_release_check_need_the_isolation_flags_and_no_bytecode(self) -> None:
        def start(flags: list, command: list, where: Path = self.checkout) -> tuple:  # type: ignore[type-arg]
            got = subprocess.run([sys.executable, *flags, "-m", *command], cwd=where, capture_output=True, text=True, encoding="utf-8",
                                 timeout=300, check=False)
            return got.returncode, got.stdout, got.stderr

        away = self.enterContext(tempfile.TemporaryDirectory())  # where a run without -B writes its bytecode
        prefix = ["-X", f"pycache_prefix={away}"]
        release = (["conformance", "--require-all", "--json", "-"], ["conformance.report", "--expected-sha256", "0" * 64, "absent.json"])
        for flags in (["-B", "-E"], ["-B", "-S"], ["-E", "-S", *prefix], ["-B", "-E", "-S", *prefix]):
            for command in release:
                with self.subTest(flags=flags, command=command[0]):
                    self.assertEqual(start(flags, command), (2, "", "release-run-needs-B-E-S\n"))
        with tempfile.TemporaryDirectory() as tmp:  # without -B Python writes bytecode beside the source, so this runs in its own copy
            clone = copy_checkout(Path(tmp, "clone"), self.checkout)
            for command in release:
                with self.subTest(flags="-E -S", command=command[0]):
                    self.assertEqual(start(["-E", "-S"], command, clone), (2, "", "release-run-needs-B-E-S\n"))
        cache = Path(self.checkout, "conformance", "__pycache__")
        cache.mkdir()
        self.addCleanup(shutil.rmtree, cache)
        (cache / "planted.cpython-0.pyc").write_bytes(b"x")
        for command in release:
            with self.subTest(command=command[0]):
                self.assertEqual(start(["-B", "-E", "-S"], command), (2, "", "bytecode-cache-present\n"))
        # the plain check proves nothing about a run, so it needs neither
        self.assertEqual(start(["-B"], ["conformance.report", "absent.json"]), (2, "", "cannot read the report: FileNotFoundError\n"))

    def test_the_release_commands_run_as_written(self) -> None:
        def command(*args: str) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
            return subprocess.run([sys.executable, "-B", "-E", "-S", "-m", *args], cwd=self.checkout, capture_output=True, timeout=600, check=False)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "r.json")
            run = command("conformance", "--require-all", "--json", "-")
            self.assertEqual(run.returncode, 0, run.stderr)
            out.write_bytes(run.stdout)
            got = command("conformance.report", "--expected-sha256", hashlib.sha256(run.stdout).hexdigest(), str(out))
            plain = command("conformance.report", str(out))
        self.assertEqual([(g.returncode, g.stdout.splitlines(), g.stderr) for g in (got, plain)], [(0, [b"verified"], b""), (0, [b"consistent"], b"")])

    def test_one_eval_prints_its_line_and_exits_zero(self) -> None:
        got = self.run_cli("RT-24")
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertIn("RT-24 FAKE_PASS", got.stdout)
        self.assertIn("FAKE_PASS 1, FAIL 0, NOT_RUN 0 (fakes only, no live provider was called)", got.stdout)

    def test_an_unknown_eval_is_refused(self) -> None:
        got = self.run_cli("RT-99")
        self.assertEqual((got.returncode, got.stdout, got.stderr), (2, "", "unknown-eval\n"))

    def test_an_eval_with_no_fixture_is_not_run(self) -> None:
        with mock.patch("conformance.__main__.fixtures", lambda: {}), contextlib.redirect_stdout(io.StringIO()) as out:
            plain = conformance_main(["RT-01"])
            required = conformance_main(["RT-01", "--require-all"])
        self.assertEqual((plain, required, out.getvalue().splitlines()[0]), (0, 1, "RT-01 NOT_RUN"))

    def test_json_prints_the_report_to_stdout_and_the_progress_to_stderr(self) -> None:
        got = subprocess.run([sys.executable, "-B", "-E", "-S", "-m", "conformance", "RT-24", "--json", "-"], cwd=self.checkout, capture_output=True,
                             timeout=300, check=False)
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertNotIn(b"\r", got.stdout)  # the release record pins these bytes, so no platform may rewrite them
        doc = json.loads(got.stdout.decode("ascii"))
        self.assertIn(b"RT-24 FAKE_PASS", got.stderr)
        self.assertEqual([(e["eval_id"], e["status"]) for e in doc["evals"]], [("RT-24", "FAKE_PASS")])
        self.assertEqual((doc["arguments"], doc["exit"]), (["RT-24"], 0))
        self.assertNotIn(self.checkout.parent.name, got.stdout.decode("ascii"))
        self.assertEqual(report.verify(doc, self.checkout), [])


    def test_json_takes_only_stdout_and_never_writes_a_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            keep = Path(tmp, "keep.json")
            keep.write_bytes(b"keep")
            for args in (["--json"], ["--json", str(keep)], ["--json", "--require-all"], ["--json", str(Path(tmp, "new.json"))]):
                with self.subTest(args):
                    self.assertEqual(self.in_process("RT-24", *args), (2, "", "report-stdout-required\n"))
            self.assertEqual(([p.name for p in Path(tmp).iterdir()], keep.read_bytes()), (["keep.json"], b"keep"))






    def test_a_report_that_cannot_be_written_exits_2_without_a_traceback(self) -> None:
        for step in ("write", "flush"):
            full = mock.Mock(**{f"{step}.side_effect": PermissionError(13, "denied", "/home/someone")})
            with self.subTest(step), mock.patch("conformance.__main__.fixtures", lambda: {}), contextlib.redirect_stderr(io.StringIO()) as err:
                code = conformance_main(["RT-01", "--json", "-"], full)
                self.assertEqual((code, err.getvalue().splitlines()[-1]), (2, "cannot write the report: PermissionError"))
                self.assertNotIn("someone", err.getvalue())

    def test_printed_problems_are_the_reports_fixed_codes(self) -> None:
        marker, secret = "/fixture/accounts/example-user/record", "sk-fake-0123456789"

        def fail(impl, run):  # type: ignore[no-untyped-def]
            run.ok(f"read {marker}", True)
            run.expect(marker, secret, "different")

        with mock.patch("conformance.__main__.fixtures", lambda: {"RT-01": fixture(scenario=fail)}):
            code, out, err = self.in_process("RT-01", "--json", "-")
        row = json.loads(out)["evals"][0]
        self.assertEqual((code, row["check_names"], row["problems"]), (1, ["check-1"], ["real: check-failed"]))
        self.assertIn("\n  real: check-failed\n", err)
        for value in ("example-user", secret):
            self.assertNotIn(value, out + err)

    def test_a_tree_that_changed_during_the_run_fails_the_command(self) -> None:
        trees = iter([{"sha256": "0" * 64, "files": 1}, {"sha256": "1" * 64, "files": 1}])
        with mock.patch("conformance.report.tree", lambda root: next(trees)), mock.patch("conformance.__main__.fixtures", lambda: {}):
            code, out, err = self.in_process("RT-24", "--json", "-")
        doc = json.loads(out)
        self.assertEqual((code, doc["problems"], doc["exit"]), (1, ["snapshot-changed-during-run"], 1))
        self.assertIn("snapshot-changed-during-run", err)

    def test_a_tree_that_cannot_be_bound_after_the_run_is_a_problem(self) -> None:
        trees = iter([{"sha256": "0" * 64, "files": 1}])

        def once(root):  # type: ignore[no-untyped-def]
            try:
                return next(trees)
            except StopIteration:
                raise ValueError("cannot bind: x") from None

        with mock.patch("conformance.report.tree", once), mock.patch("conformance.__main__.fixtures", lambda: {}):
            code, out, _ = self.in_process("RT-24", "--json", "-")
        self.assertEqual((code, json.loads(out)["problems"]), (1, ["snapshot-changed-during-run"]))

    def test_a_tree_that_cannot_be_bound_is_refused_before_the_run(self) -> None:
        def refuse(root):  # type: ignore[no-untyped-def]
            raise ValueError("cannot bind: venv/bin/python")

        with mock.patch("conformance.report.tree", refuse):
            self.assertEqual(self.in_process("RT-24", "--json", "-"), (2, "", "snapshot-unbindable\n"))



WHEN = "2026-12-06T09:00:00Z"


def tree(files: dict) -> tempfile.TemporaryDirectory:  # type: ignore[type-arg]
    tmp = tempfile.TemporaryDirectory()
    for name, data in files.items():
        path = Path(tmp.name, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return tmp


def save(doc: dict, path: Path) -> bytes:  # type: ignore[type-arg]
    data = report.render(doc).encode("ascii")
    path.write_bytes(data)
    return data


def sample(root: Path) -> dict:  # type: ignore[type-arg]
    fix = fixture()
    snap = report.tree(root)
    evals = [report.entry(fix, execute(fix)), report.not_run("RT-02")]
    return report.build(evals, snapshot=snap, after=snap, arguments=["RT-01", "RT-02"], when=WHEN)


class ReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tree({"a.py": b"x = 1\n", "pkg/b.py": b"y = 2\n", "tests/test_conformance.py": (ROOT / "tests/test_conformance.py").read_bytes()})
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        registry = mock.patch("conformance.report.fixtures", lambda: {"RT-01": fixture()})  # verify judges rows against this registry
        registry.start()
        self.addCleanup(registry.stop)

    def test_a_report_holds_each_eval_its_logs_the_host_and_the_snapshot(self) -> None:
        doc = sample(self.root)
        self.assertEqual((doc["format"], doc["version"], doc["live"], doc["generated_at"]), ("hivesos-conformance-report", 1, False, WHEN))
        self.assertEqual(doc["snapshot"], report.tree(self.root))
        self.assertEqual(doc["snapshot"]["files"], 3)
        self.assertEqual(set(doc["host"]), {"system", "release", "machine", "python"})
        self.assertEqual(doc["arguments"], ["RT-01", "RT-02"])
        first, second = doc["evals"]
        self.assertEqual((first["eval_id"], first["status"], first["title"]), ("RT-01", "FAKE_PASS", "doubling"))
        self.assertEqual(first["check_names"], ["check-1", "check-2"])
        self.assertEqual((first["checks"], first["controls"], first["problems"]), (2, ["control-1"], []))
        self.assertEqual(first["source"]["path"], "tests/test_conformance.py")
        self.assertEqual(first["source"]["sha256"], hashlib.sha256((ROOT / "tests/test_conformance.py").read_bytes()).hexdigest())
        self.assertEqual(second, {"eval_id": "RT-02", "status": "NOT_RUN", "problems": ["no-fixture"]})
        self.assertEqual(doc["counts"], {"FAKE_PASS": 1, "FAIL": 0, "NOT_RUN": 1})
        self.assertEqual(doc["problems"], [])
        self.assertEqual(report.verify(doc, self.root), [])

    def test_a_failed_check_is_logged_with_its_failure(self) -> None:
        fix = fixture(scenario=lambda impl, run: run.expect("three doubled is seven", impl.double(3), 7))
        got = report.entry(fix, execute(fix))
        self.assertEqual(got["status"], "FAIL")
        self.assertEqual(got["problems"], ["real: check-failed", "no-checks"])

    def test_every_problem_becomes_a_fixed_code(self) -> None:
        fix = fixture(sabotage={"b": REAL, "a": variant(REAL, double=lambda x: x + 2)})
        result = Result("RT-01", "FAIL", 1, ("a",), ("real: x: got 1, want 2", "real: error: OSError: /home/someone", "real: timeout: still running after 1 s",
                                                     "no-checks", "no-negative-control", "control-not-detected: b", "control-crashed: a",
                                                     "control-timed-out: b", "anything else"))
        got = report.entry(fix, result)
        self.assertEqual(got["problems"], ["real: check-failed", "real: scenario-error", "real: timeout", "no-checks", "no-negative-control",
                                           "control-not-detected: control-2", "control-crashed: control-1", "control-timed-out: control-2", "unknown-problem"])
        self.assertEqual((got["controls"], got["check_names"]), (["control-1"], ["check-1"]))

    def test_a_problem_that_only_looks_known_is_unknown(self) -> None:
        result = Result("RT-01", "FAIL", 0, (), ("no-checks: sk-fake-1", "control-crashed: not-a-planted-fault", "control-crashed", "realx: y"))
        self.assertEqual(report.entry(fixture(), result)["problems"], ["unknown-problem"] * 4)

    def test_the_report_hash_covers_every_field(self) -> None:
        doc = sample(self.root)
        doc["evals"][1]["status"] = "FAKE_PASS"
        self.assertEqual(report.verify(doc, self.root), ["report-hash-mismatch"])

    def test_counts_that_disagree_with_the_evals_are_rejected_even_when_rehashed(self) -> None:
        doc = sample(self.root)
        doc["counts"]["FAKE_PASS"] = 2
        doc["counts"]["NOT_RUN"] = 0
        resealed = report.seal({k: v for k, v in doc.items() if k != "report_sha256"})
        self.assertEqual(report.verify(resealed, self.root), ["counts-mismatch"])

    def test_a_changed_tree_no_longer_matches_the_report(self) -> None:
        doc = sample(self.root)
        (self.root / "pkg/b.py").write_bytes(b"y = 3\n")
        self.assertEqual(report.verify(doc, self.root), ["snapshot-mismatch"])

    def test_an_added_file_changes_the_snapshot(self) -> None:
        before = report.tree(self.root)
        (self.root / "new.py").write_bytes(b"")
        self.assertNotEqual(report.tree(self.root), before)

    def test_bytecode_caches_and_ignored_paths_do_not_change_the_snapshot(self) -> None:
        before = report.tree(self.root)
        for name in ("pkg/__pycache__/b.cpython-315.pyc", "c.pyc", ".DS_Store", "pkg/.DS_Store", ".git/HEAD", ".venv/x.py",
                     ".hivesos-private/x", "sessions/x", "generated/x"):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"z")
        self.assertEqual(report.tree(self.root), before)

    def test_bytecode_counts_only_outside_the_ignored_directories(self) -> None:
        for name, found in ((".venv/lib/x.pyc", False), ("pkg/stray.pyc", True), ("pkg/__pycache__/b.cpython-0.pyc", True)):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(b"x")
            with self.subTest(name):
                self.assertEqual(report.bytecode(self.root), found)

    def test_a_linked_bytecode_directory_counts_as_bytecode(self) -> None:
        elsewhere = self.enterContext(tempfile.TemporaryDirectory())
        try:
            (self.root / "pkg" / "__pycache__").symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            self.skipTest("this account cannot make symlinks")
        self.assertTrue(report.bytecode(self.root))

    def test_a_tree_that_changed_during_the_run_is_a_problem(self) -> None:
        fix = fixture()
        before = report.tree(self.root)
        (self.root / "a.py").write_bytes(b"x = 2\n")
        doc = report.build([report.entry(fix, execute(fix))], snapshot=before, after=report.tree(self.root), arguments=[], when=WHEN)
        self.assertEqual(doc["problems"], ["snapshot-changed-during-run"])

    def test_a_non_file_entry_is_refused(self) -> None:
        try:
            os.symlink(self.root / "a.py", self.root / "link.py")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRaisesRegex(ValueError, "link.py"):
            report.tree(self.root)

    def test_the_rendered_report_is_ascii_lf_json_that_reads_back_identically(self) -> None:
        doc = report.seal({"title": "caf\u00e9"})
        text = report.render(doc)
        self.assertEqual((text.isascii(), "\r" in text, text.endswith("}\n")), (True, False, True))
        self.assertEqual(json.loads(text), doc)

    def test_a_report_that_is_not_one_is_rejected(self) -> None:
        self.assertEqual(report.verify({"format": "other"}, self.root), ["not-a-report"])
        self.assertEqual(report.verify([], self.root), ["not-a-report"])

    def resealed(self, **change: object) -> dict:  # type: ignore[type-arg]
        body = {k: v for k, v in sample(self.root).items() if k != "report_sha256"}
        body.update(change)
        return report.seal(body)

    def test_a_recorded_problem_fails_verification(self) -> None:
        doc = self.resealed(problems=["snapshot-changed-during-run"], exit=1)
        self.assertEqual(report.verify(doc, self.root), ["snapshot-changed-during-run"])

    def test_a_resealed_report_claiming_live_is_rejected(self) -> None:
        live_pass = sample(self.root)["evals"]
        live_pass[1] = {**live_pass[1], "status": "LIVE_PASS"}
        for doc in (self.resealed(live=True), self.resealed(evals=live_pass, counts={"FAKE_PASS": 1, "FAIL": 0, "NOT_RUN": 0})):
            self.assertEqual(report.verify(doc, self.root), ["not-a-fake-report"])

    def test_another_version_is_not_read(self) -> None:
        self.assertEqual(report.verify(self.resealed(version=2), self.root), ["unsupported-version"])

    def test_a_sealed_report_with_missing_or_malformed_fields_is_malformed(self) -> None:
        missing = {k: v for k, v in sample(self.root).items() if k not in ("report_sha256", "snapshot")}
        for doc in (report.seal(missing), self.resealed(evals=[1]), self.resealed(problems="x"), self.resealed(problems=[1])):
            self.assertEqual(report.verify(doc, self.root), ["malformed"])

    def test_a_time_stamp_must_be_a_real_date(self) -> None:
        for when in ("2026-13-45T25:61:61Z", "2026-02-29T00:00:00Z", "2026-1-6T9:0:0Z"):  # the last one parses, but is not as written
            with self.subTest(when):
                self.assertEqual(report.verify(self.resealed(generated_at=when), self.root), ["malformed"])
        self.assertEqual(report.verify(self.resealed(generated_at="2024-02-29T23:59:59Z"), self.root), [])

    def test_an_exit_status_that_does_not_follow_is_rejected(self) -> None:
        self.assertEqual(report.verify(self.resealed(exit=1), self.root), ["exit-mismatch"])

    def test_the_exit_status_follows_the_command_rules(self) -> None:
        snap = report.tree(self.root)
        unrun = [report.not_run("RT-01")]
        self.assertEqual(report.build(unrun, snapshot=snap, after=snap, arguments=["RT-01"], when=WHEN)["exit"], 0)
        self.assertEqual(report.build(unrun, snapshot=snap, after=snap, arguments=["--require-all"], when=WHEN)["exit"], 1)
        self.assertEqual(report.build(unrun, snapshot=snap, after=None, arguments=[], when=WHEN)["exit"], 1)

    def test_verify_reports_a_tree_it_cannot_bind(self) -> None:
        doc = sample(self.root)
        try:
            os.symlink(self.root / "a.py", self.root / "link.py")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        self.assertEqual(report.verify(doc, self.root), ["snapshot-unbindable"])

    def test_a_report_must_cover_exactly_the_evals_it_was_asked_for(self) -> None:
        self.enterContext(mock.patch("conformance.report.fixtures", lambda: {}))  # every row here is an eval with no fixture
        snap = report.tree(self.root)
        cases = (([], ["--require-all"]), ([report.not_run("RT-01")], ["RT-01", "RT-02"]), ([report.not_run("RT-02"), report.not_run("RT-01")], ["RT-01", "RT-02"]),
                 ([report.not_run("RT-01")], ["RT-01", "--json"]), ([report.not_run("RT-99")], ["RT-99"]))
        for rows, arguments in cases:
            with self.subTest(arguments):
                doc = report.build(rows, snapshot=snap, after=snap, arguments=arguments, when=WHEN)
                self.assertEqual(report.verify(doc, self.root), ["eval-coverage-mismatch"])
        every = report.build([report.not_run(e) for e in EVAL_IDS], snapshot=snap, after=snap, arguments=["--require-all"], when=WHEN)
        self.assertEqual((every["exit"], report.verify(every, self.root)), (1, []))
        default = report.build([report.not_run(e) for e in EVAL_IDS], snapshot=snap, after=snap, arguments=[], when=WHEN)
        self.assertEqual(report.verify(default, self.root), [])

    def test_each_row_must_be_consistent_and_bound_to_its_source(self) -> None:
        first, second = sample(self.root)["evals"]
        bad_rows = ({"eval_id": "RT-01", "status": "FAKE_PASS"}, {**first, "problems": ["real: check-failed"]}, {**first, "checks": 0, "check_names": []},
                    {**first, "controls": []}, {**first, "check_names": ["check-1"]}, {**first, "check_names": ["x", "y"]},
                    {**first, "source": {**first["source"], "sha256": "0" * 64}}, {**first, "source": {**first["source"], "path": "pkg/b.py"}},
                    {**first, "status": "FAIL"}, {"eval_id": "RT-01", "status": "NOT_RUN", "problems": []}, {**first, "checks": True}, {**first, "checks": True, "check_names": ["check-1"]},
                    {**first, "status": "FAIL", "checks": -1, "check_names": [], "problems": ["real: check-failed"]},
                    # a resealer forging evidence or carrying free text
                    {**first, "source": {"path": "absent.py"}}, {**first, "source": {"path": "pkg/b.py", "sha256": hashlib.sha256(b"y = 2\n").hexdigest()}},
                    {**first, "source": {**first["source"], "note": "x"}}, {**first, "log": "sk-fake-0123"}, {**first, "title": "/home/someone"},
                    {**first, "status": "FAIL", "problems": ["real: got /home/someone"]}, {**first, "controls": ["/home/someone"]},
                    {**first, "status": "FAIL", "controls": ["control-2"], "problems": ["real: check-failed"]}, {**first, "checks": 10 ** 12},
                    report.not_run("RT-01"))
        for bad in bad_rows:
            with self.subTest(bad):
                counts = report.tally([bad, second])
                self.assertEqual(report.verify(self.resealed(evals=[bad, second], counts=counts,
                                                             exit=report.exit_status(counts, ["RT-01", "RT-02"], [])), self.root), ["fixture-evidence-mismatch"])

    def test_counts_and_exit_must_have_their_shape(self) -> None:
        for change in ({"counts": {"FAKE_PASS": 1, "FAIL": 0}}, {"counts": [1]}, {"exit": "0"}, {"version": True}, {"arguments": "RT-01"},
                       {"log": "x"}, {"host": {"system": "x", "node": "someone"}}, {"host": {"system": 1, "release": "", "machine": "", "python": ""}},
                       {"generated_at": 1}, {"problems": ["/home/someone"], "exit": 1}):
            with self.subTest(change):
                self.assertEqual(report.verify(self.resealed(**change), self.root), ["malformed"])

    def test_verify_reports_a_name_it_cannot_frame(self) -> None:
        doc = sample(self.root)
        try:
            (self.root / os.fsdecode(b"\xff.py")).write_bytes(b"")
        except (OSError, ValueError):
            self.skipTest("this file system only takes UTF-8 names")
        self.assertEqual(report.verify(doc, self.root), ["snapshot-unbindable"])

    def test_the_verify_command_prints_codes_and_exits_by_them(self) -> None:
        away = Path(self.enterContext(tempfile.TemporaryDirectory()))  # outside the tree the reports are bound to
        good, bad, junk = away / "good.json", away / "bad.json", away / "junk.json"
        save(sample(self.root), good)
        save(self.resealed(exit=1), bad)
        junk.write_text("{", encoding="utf-8")
        got = []
        for args in ([str(good)], [str(bad)], [str(junk)], [str(away / "none.json")], [], [str(good), str(bad)], ["--expected-sha256", "x"],
                     ["--other", "x", str(good)]):
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                got.append((report.main(args, self.root), out.getvalue(), err.getvalue()))
        usage = (2, "", "usage: python3 -m conformance.report [--expected-sha256 DIGEST] PATH\n")
        self.assertEqual(got, [(0, "consistent\n", ""), (1, "exit-mismatch\n", ""), (2, "", "cannot read the report: ValueError\n"),
                               (2, "", "cannot read the report: FileNotFoundError\n"), usage, usage, usage, usage])

    def complete(self) -> tuple:  # type: ignore[type-arg]
        """A registry with a fixture for every eval, and the report of a full passing run on it."""
        known = {e: fixture(eval_id=e) for e in EVAL_IDS}
        self.enterContext(mock.patch("conformance.report.fixtures", lambda: known))
        snap = report.tree(self.root)
        rows = [report.entry(f, execute(f)) for f in known.values()]
        return rows, report.build(rows, snapshot=snap, after=snap, arguments=["--require-all"], when=WHEN)

    def release(self, data: bytes, digest: str) -> tuple:  # type: ignore[type-arg]
        path = Path(self.enterContext(tempfile.TemporaryDirectory()), "r.json")
        path.write_bytes(data)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = report.main(["--expected-sha256", digest, str(path)], self.root)
        return code, out.getvalue(), err.getvalue()

    def test_the_release_check_takes_only_the_exact_pinned_file(self) -> None:
        rows, doc = self.complete()
        data = report.render(doc).encode("ascii")
        pin = hashlib.sha256(data).hexdigest()
        self.assertEqual(self.release(data, pin), (0, "verified\n", ""))
        self.assertEqual(self.release(data, pin.upper()), (0, "verified\n", ""))  # Windows hash tools print upper case
        more = {**rows[0], "checks": 3, "check_names": ["check-1", "check-2", "check-3"]}
        body = {k: v for k, v in doc.items() if k != "report_sha256"}
        forged = report.seal({**body, "evals": [more, *rows[1:]]})
        self.assertEqual(report.verify(forged, self.root), [])  # consistent, so only the pin can tell
        for changed in (report.render(forged).encode("ascii"), data + b" "):
            self.assertEqual(self.release(changed, pin), (1, "release-evidence-mismatch\n", ""))

    def test_the_release_check_takes_only_a_complete_passing_run(self) -> None:
        rows, doc = self.complete()
        body = {k: v for k, v in doc.items() if k != "report_sha256"}
        failed = [{**rows[0], "status": "FAIL", "checks": 0, "check_names": [], "problems": ["real: check-failed", "no-checks"]}, *rows[1:]]
        for name, change, want in (("a failed eval", {"evals": failed, "counts": report.tally(failed), "exit": 1}, "release-evals-incomplete"),
                                   ("no --require-all", {"arguments": []}, "release-evals-incomplete"),
                                   ("inconsistent", {"exit": 1}, "exit-mismatch")):
            data = report.render(report.seal({**body, **change})).encode("ascii")
            with self.subTest(name):
                self.assertEqual(self.release(data, hashlib.sha256(data).hexdigest()), (1, want + "\n", ""))
        other = b"{}"
        self.assertEqual(self.release(other, hashlib.sha256(other).hexdigest()), (1, "not-a-report\n", ""))
        junk = b"\xff"
        self.assertEqual(self.release(junk, hashlib.sha256(junk).hexdigest()), (2, "", "cannot read the report: UnicodeDecodeError\n"))

    def judged(self, row: dict) -> list:  # type: ignore[type-arg]
        second = report.not_run("RT-02")
        counts = report.tally([row, second])
        return report.verify(self.resealed(evals=[row, second], counts=counts, exit=report.exit_status(counts, ["RT-01", "RT-02"], [])), self.root)

    def test_a_row_status_must_follow_its_problems(self) -> None:
        first = sample(self.root)["evals"][0]
        nothing = {**first, "checks": 0, "check_names": [], "controls": []}
        bad = ({**first, "status": "NOT_RUN", "problems": ["real: check-failed"]},  # a failed check relabelled
               {**first, "status": "FAIL", "controls": [], "problems": ["control-timed-out: control-1"]},  # only a time limit
               {**first, "status": "FAIL", "problems": ["control-not-detected: control-1"]},  # a fault both caught and missed
               {**first, "status": "FAIL", "controls": [], "problems": ["real: check-failed"]},  # a fault left out
               {**first, "status": "FAIL", "problems": ["real: check-failed", "no-checks"]},  # two checks counted
               {**nothing, "status": "FAIL", "controls": ["control-1"], "problems": ["real: check-failed"]},  # no checks, not said
               {**first, "status": "FAIL", "problems": ["no-negative-control"]},  # it has one
               {**nothing, "status": "FAIL", "problems": ["real: timeout"]},  # nothing completed failed
               {**nothing, "status": "NOT_RUN", "problems": ["real: check-failed", "real: timeout"]},  # something did
               {**nothing, "status": "FAIL", "problems": ["real: timeout", "real: check-failed"]},  # the time limit ends a run
               {**first, "status": "NOT_RUN", "controls": [], "problems": ["real: timeout"]},  # a stopped run counts no check
               {**nothing, "status": "NOT_RUN", "controls": ["control-1"], "problems": ["real: timeout"]},  # nor tries a fault
               {**nothing, "status": "FAIL", "problems": ["/home/someone", "real: timeout"]})  # and carries only its codes
        for row in bad:
            with self.subTest(row):
                self.assertEqual(self.judged(row), ["fixture-evidence-mismatch"])

    def test_caught_faults_are_listed_in_the_order_they_are_tried(self) -> None:
        wrong = variant(REAL, double=lambda x: x + 2)
        fix = fixture(sabotage={"a": wrong, "b": wrong})
        with mock.patch("conformance.report.fixtures", lambda: {"RT-01": fix}):
            row = report.entry(fix, execute(fix))
            self.assertEqual((self.judged(row), self.judged({**row, "controls": row["controls"][::-1]})), ([], ["fixture-evidence-mismatch"]))

    def test_every_row_the_runner_can_give_verifies(self) -> None:
        stop = threading.Event()
        self.addCleanup(stop.set)

        def hang(x):  # type: ignore[no-untyped-def]
            stop.wait()
            return x * 2

        def fail_then_hang(impl, run):  # type: ignore[no-untyped-def]
            run.ok("no", False)
            impl.double(1)
            stop.wait()

        wrong = variant(REAL, double=lambda x: x + 2)
        cases = {"pass": fixture(), "real fails": fixture(impl=wrong), "no checks": fixture(scenario=lambda impl, run: None),
                 "no control": fixture(sabotage={}), "control missed": fixture(sabotage={"same": REAL}),
                 "control crashes": fixture(sabotage={"raises": variant(REAL, double=None)}),
                 "control hangs": fixture(sabotage={"hangs": variant(REAL, double=hang), "adds": wrong}),
                 "real hangs": fixture(impl=variant(REAL, double=hang)), "fails then hangs": fixture(scenario=fail_then_hang),
                 "exits": fixture(scenario=lambda impl, run: sys.exit(0))}
        for name, fix in cases.items():
            with self.subTest(name), mock.patch("conformance.report.fixtures", lambda: {"RT-01": fix}):
                self.assertEqual(self.judged(report.entry(fix, execute(fix, timeout=0.5))), [])

    def test_free_text_in_the_stamp_the_host_or_the_snapshot_is_malformed(self) -> None:
        doc = sample(self.root)
        host = doc["host"]
        for change in ({"generated_at": "/home/someone"}, {"generated_at": WHEN + " sk-fake-0123"},
                       {"host": {**host, "release": "6.8.1-sk-fake-0123"}}, {"host": {**host, "machine": "sk-fake-0123"}},
                       {"host": {**host, "system": "someone"}}, {"host": {**host, "python": "3.13.0 someone"}}, {"host": {"system": "Linux"}},
                       {"snapshot": {**doc["snapshot"], "files": True}}, {"snapshot": "x"}):
            with self.subTest(change):
                self.assertEqual(report.verify(self.resealed(**change), self.root), ["malformed"])

    def test_the_host_the_report_carries_holds_no_free_text(self) -> None:
        for raw, want in (({"system": "Linux", "release": "6.19.8-200.fc44.x86_64", "machine": "x86_64", "python": "3.13.1"},
                           {"system": "Linux", "release": "6.19.8", "machine": "x86_64", "python": "3.13.1"}),
                          ({"system": "someone", "release": "someone's build", "machine": "someone", "python": "3.15.2"},
                           {"system": "unknown", "release": "unknown", "machine": "unknown", "python": "3.15.2"})):
            with self.subTest(raw["system"]), mock.patch("conformance.report._host", lambda: dict(raw)):
                doc = sample(self.root)
                self.assertEqual((doc["host"], report.verify(doc, self.root)), (want, []))

    def test_a_report_file_that_hides_a_value_or_nests_too_deep_is_unreadable(self) -> None:
        away = Path(self.enterContext(tempfile.TemporaryDirectory()))
        save(sample(self.root), away / "good.json")
        twice = (away / "good.json").read_text(encoding="utf-8").replace('"host": {', '"host": "sk-fake-0123",\n  "host": {', 1)
        for name, text, kind in (("twice.json", twice, "ValueError"), ("deep.json", "[" * 200000 + "]" * 200000, "RecursionError")):
            (away / name).write_text(text, encoding="utf-8")
            with self.subTest(name), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(report.main([str(away / name)], self.root), 2)
                self.assertEqual((out.getvalue(), err.getvalue()), ("", f"cannot read the report: {kind}\n"))


if __name__ == "__main__":
    unittest.main()
