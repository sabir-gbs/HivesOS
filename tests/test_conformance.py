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
        for eval_id, fix in fixtures().items():
            with self.subTest(eval_id):
                got = execute(fix)
                self.assertEqual((got.status, got.problems), ("FAKE_PASS", ()))
                self.assertGreaterEqual(len(got.controls), 1)
                self.assertGreaterEqual(got.checks, 5)


def copy_checkout(dest: Path) -> Path:
    """A copy of the repository without git data, ignored directories, bytecode or links, so a command under test can never write into the real one."""
    def ignored(directory: str, names: list) -> list:  # type: ignore[type-arg]
        return [n for n in names if n in report.SKIP_TOP or n in report.SKIP_ANY or n.endswith(".pyc") or Path(directory, n).is_symlink()]

    shutil.copytree(ROOT, dest, ignore=ignored)
    return dest


class CommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.checkout = copy_checkout(Path(scratch.name, "checkout"))

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:  # type: ignore[type-arg]
        return subprocess.run([sys.executable, "-B", "-m", "conformance", *args], cwd=self.checkout, capture_output=True, text=True, encoding="utf-8",
                              timeout=300, check=False)

    def test_cli_runs_are_confined_to_the_scratch_checkout(self) -> None:
        with mock.patch("subprocess.run") as run:
            self.run_cli("RT-24")
        args, kwargs = run.call_args
        self.assertEqual((kwargs["cwd"], "-B" in args[0]), (self.checkout, True))
        self.assertFalse(Path(kwargs["cwd"]).resolve().is_relative_to(ROOT.resolve()))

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

    def test_json_writes_a_report_bound_to_this_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp, "report.json")
            got = self.run_cli("RT-24", "--json", str(out))
            self.assertEqual(got.returncode, 0, got.stderr)
            doc = json.loads(out.read_text(encoding="utf-8"))
        self.assertIn("RT-24 FAKE_PASS", got.stdout)
        self.assertEqual([(e["eval_id"], e["status"]) for e in doc["evals"]], [("RT-24", "FAKE_PASS")])
        self.assertEqual((doc["arguments"], doc["exit"]), (["RT-24"], 0))
        self.assertNotIn(Path(tmp).name, json.dumps(doc))
        self.assertEqual(report.verify(doc, self.checkout), [])

    def test_a_directory_name_is_never_a_report_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            root = Path(tmp).resolve() / "repo"
            root.mkdir()
            self.assertEqual([report.output_path(v, root) for v in ("", ".", "..", tmp)], [None, None, None, None])
            self.assertEqual(report.output_path("r.json", root), Path(tmp).resolve() / "r.json")

    def test_json_needs_a_path(self) -> None:
        got = self.run_cli("RT-24", "--json")
        self.assertEqual((got.returncode, got.stdout), (2, ""))
        self.assertIn("--json needs a path", got.stderr)

    # These two tests aim the command at files it must refuse, so they run in a scratch tree: against faulty code they must not touch the repository.
    def test_json_does_not_take_a_flag_as_its_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), mock.patch("conformance.__main__.ROOT", Path(tmp).resolve()), \
                mock.patch("conformance.__main__.fixtures", lambda: {}), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = conformance_main(["--json", "--require-all"])
            made = Path(tmp, "--require-all").exists()
        self.assertEqual((code, out.getvalue(), made), (2, "", False))
        self.assertIn("--json needs a path", err.getvalue())

    def test_json_refuses_a_destination_inside_the_repository(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("SPEC.md", "pkg/a.py", ".git/HEAD"):
                Path(root, name).parent.mkdir(parents=True, exist_ok=True)
                Path(root, name).write_bytes(b"keep")
            before = report.tree(root)
            for target in (root / "SPEC.md", root / "pkg" / "r.json", root / "r.json", root / ".git" / "HEAD", root / "generated", root):
                with self.subTest(target.name), mock.patch("conformance.__main__.ROOT", root), mock.patch("conformance.__main__.fixtures", lambda: {}), \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                    code = conformance_main(["RT-24", "--json", str(target)])
                self.assertEqual((code, out.getvalue()), (2, ""))
                self.assertIn("--json must name a new file outside the repository or under generated/", err.getvalue())
            self.assertEqual((report.tree(root), Path(root, ".git/HEAD").read_bytes()), (before, b"keep"))
            self.assertEqual(sorted(p.name for p in root.iterdir()), [".git", "SPEC.md", "pkg"])

    def test_the_output_rule_judges_the_real_repository(self) -> None:
        for path, allowed in ((ROOT / "HIVESOS.md", False), (ROOT / "r.json", False), (ROOT / "generated", False), (ROOT, False),
                              (ROOT / "generated" / "r.json", True), (ROOT.parent / "r.json", True)):
            self.assertEqual(report.allowed_output(path), allowed, path.name)
        other_case = Path(str(ROOT).swapcase(), "HIVESOS.md")
        if other_case.exists():  # a case-insensitive file system: the same file under another spelling is still inside
            self.assertFalse(report.allowed_output(other_case))

    def test_the_output_rule_goes_by_identity_not_spelling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "repo"
            (root / "generated").mkdir(parents=True)
            try:
                os.symlink(root, base / "alias")
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available here")
            self.assertFalse(report.allowed_output(base / "alias" / "SPEC.md", root))
            self.assertTrue(report.allowed_output(base / "alias" / "generated" / "r.json", root))
            self.assertTrue(report.allowed_output(base / "other.json", root))

    def test_json_refuses_a_link_as_the_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "repo"
            (root / "generated").mkdir(parents=True)
            victim = base / "keep"
            victim.write_bytes(b"keep")
            link = root / "generated" / "r.json"
            try:
                link.symlink_to(victim)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are not available here")
            with mock.patch("conformance.__main__.ROOT", root), mock.patch("conformance.__main__.fixtures", lambda: {}), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                code = conformance_main(["RT-01", "--json", str(link)])
            self.assertEqual((code, victim.read_bytes(), link.is_symlink()), (2, b"keep", True))
            self.assertIn("--json must name a new file", err.getvalue())

    def test_a_report_that_cannot_be_written_exits_2_without_a_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.__main__.fixtures", lambda: {}), \
                mock.patch("conformance.report.write", side_effect=PermissionError(13, "denied", str(Path(tmp, "r.json")))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = conformance_main(["RT-01", "--json", str(Path(tmp, "r.json"))])
        self.assertEqual((code, err.getvalue()), (2, "cannot write the report: PermissionError\n"))

    def test_printed_problems_are_the_reports_fixed_codes(self) -> None:
        marker, secret = "/fixture/accounts/example-user/record", "sk-fake-0123456789"

        def fail(impl, run):  # type: ignore[no-untyped-def]
            run.ok(f"read {marker}", True)
            run.expect(marker, secret, "different")

        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.__main__.fixtures", lambda: {"RT-01": fixture(scenario=fail)}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = conformance_main(["RT-01", "--json", str(Path(tmp, "r.json"))])
            row = json.loads(Path(tmp, "r.json").read_text(encoding="utf-8"))["evals"][0]
        self.assertEqual((code, row["check_names"], row["problems"]), (1, ["check-1"], ["real: check-failed"]))
        self.assertIn("\n  real: check-failed\n", out.getvalue())
        for value in ("example-user", secret):
            self.assertNotIn(value, out.getvalue())
            self.assertNotIn(value, json.dumps(row))

    def test_json_may_write_under_the_ignored_generated_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.__main__.ROOT", Path(tmp).resolve()), \
                mock.patch("conformance.__main__.fixtures", lambda: {}), contextlib.redirect_stdout(io.StringIO()):
            Path(tmp, "a.py").write_bytes(b"x = 1\n")
            out = Path(tmp, "generated", "sub", "r.json")
            code = conformance_main(["RT-24", "--json", str(out)])
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual((code, report.verify(doc, tmp)), (0, []))
            self.assertEqual(doc["snapshot"]["files"], 1)

    def test_a_tree_that_changed_during_the_run_fails_the_command(self) -> None:
        trees = iter([{"sha256": "0" * 64, "files": 1}, {"sha256": "1" * 64, "files": 1}])
        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.report.tree", lambda root: next(trees)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = conformance_main(["RT-24", "--json", str(Path(tmp, "r.json"))])
            doc = json.loads(Path(tmp, "r.json").read_text(encoding="utf-8"))
        self.assertEqual((code, doc["problems"], doc["exit"]), (1, ["snapshot-changed-during-run"], 1))
        self.assertIn("snapshot-changed-during-run", out.getvalue())

    def test_a_tree_that_cannot_be_bound_after_the_run_is_a_problem(self) -> None:
        trees = iter([{"sha256": "0" * 64, "files": 1}])

        def once(root):  # type: ignore[no-untyped-def]
            try:
                return next(trees)
            except StopIteration:
                raise ValueError("cannot bind: x") from None

        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.report.tree", once), contextlib.redirect_stdout(io.StringIO()):
            code = conformance_main(["RT-24", "--json", str(Path(tmp, "r.json"))])
            doc = json.loads(Path(tmp, "r.json").read_text(encoding="utf-8"))
        self.assertEqual((code, doc["problems"]), (1, ["snapshot-changed-during-run"]))

    def test_a_tree_that_cannot_be_bound_is_refused_before_the_run(self) -> None:
        def refuse(root):  # type: ignore[no-untyped-def]
            raise ValueError("cannot bind: venv/bin/python")

        with tempfile.TemporaryDirectory() as tmp, mock.patch("conformance.report.tree", refuse), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = conformance_main(["RT-24", "--json", str(Path(tmp, "r.json"))])
            written = Path(tmp, "r.json").exists()
        self.assertEqual((code, written, out.getvalue()), (2, False, ""))
        self.assertIn("cannot bind: venv/bin/python", err.getvalue())



WHEN = "2026-12-06T09:00:00Z"


def tree(files: dict) -> tempfile.TemporaryDirectory:  # type: ignore[type-arg]
    tmp = tempfile.TemporaryDirectory()
    for name, data in files.items():
        path = Path(tmp.name, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return tmp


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

    def test_write_gives_lf_json_that_reads_back_identically(self) -> None:
        doc = sample(self.root)
        out = Path(self.tmp.name, "out", "report.json")
        out.parent.mkdir()
        report.write(doc, out)
        data = out.read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertEqual(json.loads(data.decode("utf-8")), doc)
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["report.json"])

    def test_write_never_follows_a_planted_temporary_file(self) -> None:
        doc = sample(self.root)
        victim = self.root / "victim.txt"
        victim.write_bytes(b"keep")
        try:
            os.symlink(victim, self.root / "r.json.tmp")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        report.write(doc, self.root / "r.json")
        self.assertEqual((victim.read_bytes(), json.loads((self.root / "r.json").read_text(encoding="utf-8"))), (b"keep", doc))

    def test_write_creates_the_directory_and_leaves_no_temporary_file(self) -> None:
        out = self.root / "generated" / "deep" / "r.json"
        report.write(sample(self.root), out)
        self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["r.json"])

    def test_a_failed_write_leaves_no_temporary_file(self) -> None:
        out = self.root / "out" / "r.json"
        with mock.patch("conformance.report.os.replace", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            report.write(sample(self.root), out)
        self.assertEqual(list(out.parent.iterdir()), [])

    def test_write_refuses_a_value_with_no_single_json_form_and_writes_nothing(self) -> None:
        out = self.root / "out" / "r.json"
        out.parent.mkdir()
        with self.assertRaises(ValueError):
            report.write({"x": 0.5}, out)
        self.assertEqual(list(out.parent.iterdir()), [])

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
                    {**first, "status": "FAIL", "checks": -1, "check_names": [], "problems": ["real: check-failed"]})
        for bad in bad_rows:
            with self.subTest(bad):
                counts = report.tally([bad, second])
                self.assertEqual(report.verify(self.resealed(evals=[bad, second], counts=counts,
                                                             exit=report.exit_status(counts, ["RT-01", "RT-02"], [])), self.root), ["fixture-evidence-mismatch"])

    def test_counts_and_exit_must_have_their_shape(self) -> None:
        for change in ({"counts": {"FAKE_PASS": 1, "FAIL": 0}}, {"counts": [1]}, {"exit": "0"}, {"version": True}, {"arguments": "RT-01"}):
            with self.subTest(change):
                self.assertEqual(report.verify(self.resealed(**change), self.root), ["malformed"])



if __name__ == "__main__":
    unittest.main()
