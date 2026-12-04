# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scan before change: HIVESOS.md section 7.6, runtime eval RT-25 on fixtures."""
import copy
import hashlib
import os
import tempfile
import unittest
from pathlib import Path

from hivesos.evidence import digest
from hivesos.scan import Verdict, amend, run_search, verdict_matches, verify
from hivesos.workspace import Change, Patch, Snapshot, diff, materialize, snapshot
from tests.records import sha

FILES = {
    "lib/a.py": b"def f():\n    return 1\n",
    "lib/b.py": b"from a import f\nf()\n",
    "tests/test_a.py": b"import a\n",
    "docs/x.md": b"hello f\n",
}
BASE = Snapshot({name: sha(data) for name, data in FILES.items()})
WP = "wp-1"
WHEN = "2026-12-05T09:00:00Z"


def hits_sha(hits: list[str]) -> str:
    return hashlib.sha256("\n".join(hits).encode("utf-8")).hexdigest()


F_HITS = ["lib/a.py:1", "lib/b.py:1", "lib/b.py:2"]  # r"\bf\b" over the python files, worked out by hand


def record(**over):  # type: ignore[no-untyped-def]
    rec = {
        "scan_id": "scan-1", "work_package_id": WP, "base_snapshot": BASE.digest,
        "files_read": [{"path": "lib/a.py", "sha256": BASE.files["lib/a.py"]}, {"path": "lib/b.py", "sha256": BASE.files["lib/b.py"]}, {"path": "tests/test_a.py", "sha256": BASE.files["tests/test_a.py"]}],
        "searches": [{"pattern": r"\bf\b", "scope": "**/*.py", "count": 3, "result_sha256": hits_sha(F_HITS)}],
        "reach_list": [{"path": "lib/a.py", "reason": "the function"}, {"path": "lib/b.py", "reason": "its caller"}, {"path": "tests/test_a.py", "reason": "its test"}],
        "minimal_change": "Return 2 from f and update the caller and the test.", "amendments": [],
    }
    rec.update(over)
    return rec


def patch(**edits: bytes | None) -> Patch:
    """A patch on BASE. A name given as None is deleted, a new name is created."""
    changes = {}
    for name, content in edits.items():
        path = name.replace("__", "/").replace("_dot_", ".")
        changes[path] = Change(BASE.files.get(path), content)
    return Patch(changes)


def minimal() -> Patch:
    return Patch({"lib/a.py": Change(BASE.files["lib/a.py"], b"def f():\n    return 2\n"), "lib/b.py": Change(BASE.files["lib/b.py"], b"from a import f\nf() + 0\n"),
                  "tests/test_a.py": Change(BASE.files["tests/test_a.py"], b"import a\nassert a.f() == 2\n")})


def check(scan, changes=None, **kw):  # type: ignore[no-untyped-def]
    return verify(scan, FILES, minimal() if changes is None else changes, work_package=kw.pop("work_package", WP), **kw)


class SearchTests(unittest.TestCase):
    def test_the_hits_are_path_and_line_sorted_and_hashed(self) -> None:
        self.assertEqual(run_search(FILES, r"\bf\b", "**/*.py"), (3, hits_sha(F_HITS)))

    def test_the_scope_limits_the_files_searched(self) -> None:
        self.assertEqual(run_search(FILES, r"\bf\b", "lib/b.py"), (2, hits_sha(["lib/b.py:1", "lib/b.py:2"])))
        self.assertEqual(run_search(FILES, "hello", "**/*.py"), (0, hits_sha([])))
        self.assertEqual(run_search(FILES, "hello", "**/*.md"), (1, hits_sha(["docs/x.md:1"])))

    def test_a_search_is_case_sensitive_and_the_scope_is_case_insensitive(self) -> None:
        self.assertEqual(run_search(FILES, "DEF", "**/*.py")[0], 0)
        self.assertEqual(run_search(FILES, "def", "LIB/**")[0], 1)

    def test_a_binary_file_is_skipped_and_bad_utf8_never_raises(self) -> None:
        files = {"a.bin": b"f\x00f", "b.txt": b"caf\xff f\n"}
        self.assertEqual(run_search(files, "f", "**"), (1, hits_sha(["b.txt:1"])))

    def test_windows_line_endings_count_lines_once(self) -> None:
        self.assertEqual(run_search({"a.txt": b"x\r\nf\r\nf\r\n"}, "f", "**"), (2, hits_sha(["a.txt:2", "a.txt:3"])))

    def test_files_are_searched_in_name_order_whatever_the_insertion_order(self) -> None:
        self.assertEqual(run_search({"b.txt": b"f\n", "a.txt": b"f\n"}, "f", "**"), (2, hits_sha(["a.txt:1", "b.txt:1"])))

    def test_an_empty_scope_is_refused_even_with_no_files(self) -> None:
        with self.assertRaises(ValueError):
            run_search({}, "f", "")

    def test_a_bad_pattern_or_scope_is_refused(self) -> None:
        for pattern, scope in (("(", "**"), ("", "**"), ("a" * 201, "**"), (5, "**"), ("a", ""), ("a", 5)):
            with self.subTest(pattern=pattern, scope=scope), self.assertRaises(ValueError):
                run_search(FILES, pattern, scope)  # type: ignore[arg-type]


class AcceptedTests(unittest.TestCase):
    def test_a_valid_minimal_change_is_accepted_with_the_comparison_recorded(self) -> None:
        scan = record()
        got = check(scan)
        self.assertEqual((got.status, got.reasons, got.comparison, got.record_sha256), ("accepted", (), "within", digest(scan)))

    def test_a_file_created_by_the_change_needs_no_prior_read_and_a_deleted_reach_file_counts_as_changed(self) -> None:
        scan = record(reach_list=[{"path": "lib/new.py", "reason": "the new module"}, {"path": "docs/x.md", "reason": "retired"}],
                      files_read=[{"path": "docs/x.md", "sha256": BASE.files["docs/x.md"]}], searches=[])
        changes = Patch({"lib/new.py": Change(None, b"x = 1\n"), "docs/x.md": Change(BASE.files["docs/x.md"], None)})
        self.assertEqual(check(scan, changes).status, "accepted")

    def test_the_verdict_is_bound_to_the_exact_record(self) -> None:
        scan = record()
        got = check(scan)
        self.assertTrue(verdict_matches(got, scan))
        self.assertFalse(verdict_matches(got, record(minimal_change="Something else entirely.")))
        self.assertFalse(verdict_matches(got, {**scan, "amendments": [{"path": "lib/b.py", "kind": "unchanged", "reason": "later", "timestamp": WHEN}]}))
        self.assertFalse(verdict_matches(got, None))
        self.assertFalse(verdict_matches(check(None), None))
        self.assertFalse(verdict_matches("accepted", scan))  # type: ignore[arg-type]

    def test_a_record_that_cannot_be_hashed_never_matches(self) -> None:
        got = check(record())
        self.assertFalse(verdict_matches(got, {"x": 1.5}))
        self.assertFalse(verdict_matches(got, {"x": (1, 2)}))

    def test_the_same_inputs_give_the_same_verdict(self) -> None:
        self.assertEqual(check(record()), check(record()))


class RejectedTests(unittest.TestCase):
    def test_an_edit_with_no_scan_record_is_rejected(self) -> None:
        got = check(None)
        self.assertEqual((got.status, got.reasons, got.comparison, got.record_sha256), ("rejected", ("scan-missing",), None, None))

    def test_garbage_in_place_of_a_record_is_invalid_and_never_raises(self) -> None:
        for bad in ([], 5, "scan", {}, {"scan_id": "x"}, {**record(), "extra": 1}, copy.deepcopy(record())["files_read"]):
            with self.subTest(bad):
                got = check(bad)
                self.assertEqual((got.status, got.record_sha256), ("invalid", None))
                self.assertTrue(got.reasons and all(r.startswith("malformed:") for r in got.reasons))


class MalformedTests(unittest.TestCase):
    def test_each_malformed_field_is_named(self) -> None:
        entry = {"path": "lib/a.py", "sha256": BASE.files["lib/a.py"]}
        search = {"pattern": "f", "scope": "**", "count": 1, "result_sha256": hits_sha(["lib/a.py:1"])}
        reach = {"path": "lib/a.py", "reason": "r"}
        amend_ok = {"path": "lib/a.py", "kind": "unchanged", "reason": "r", "timestamp": WHEN}
        cases = {
            "scan_id": record(scan_id="bad id"), "work_package_id": record(work_package_id=""), "base_snapshot": record(base_snapshot="abc"),
            "files_read": record(files_read="lib/a.py"), "searches": record(searches={}), "reach_list": record(reach_list=[]), "minimal_change": record(minimal_change=""),
            "amendments": record(amendments="none"),
        }
        entries = {
            "files_read": [{**entry, "extra": 1}, {"path": "lib/a.py"}, {**entry, "sha256": "abc"}, {**entry, "path": "../x"}, {**entry, "path": ""}, "lib/a.py", entry | {"path": "/abs"}, [entry, {**entry, "path": "LIB/A.PY"}]],
            "searches": [{**search, "extra": 1}, {**search, "count": -1}, {**search, "count": True}, {**search, "count": 1.0}, {**search, "result_sha256": "abc"}, {**search, "pattern": ""}, {**search, "scope": 5}, "f"],
            "reach_list": [{**reach, "extra": 1}, {**reach, "reason": ""}, {**reach, "path": "a\\b"}, [reach, {**reach, "path": "Lib/A.py"}], "lib/a.py"],
            "amendments": [{**amend_ok, "extra": 1}, {**amend_ok, "kind": "other"}, {**amend_ok, "reason": ""}, {**amend_ok, "timestamp": "yesterday"}, {**amend_ok, "path": "lib/zzz.py"},
                           {**amend_ok, "kind": "reach", "path": "lib/a.py"}, "x"],
        }
        for name, rec in cases.items():
            with self.subTest(name):
                self.assertEqual(check(rec).reasons, (f"malformed:{name}",))
        for name, bads in entries.items():
            for bad in bads:
                with self.subTest(name, bad=bad):
                    value = bad if isinstance(bad, list) else [bad]
                    self.assertEqual(check(record(**{name: value})).reasons, (f"malformed:{name}",))

    def test_a_row_that_is_a_list_of_the_right_names_is_still_malformed(self) -> None:
        rows = {"files_read": ["path", "sha256"], "searches": ["pattern", "scope", "count", "result_sha256"], "reach_list": ["path", "reason"], "amendments": ["path", "kind", "reason", "timestamp"]}
        for name, row in rows.items():
            with self.subTest(name):
                self.assertEqual(check(record(**{name: [row]})).reasons, (f"malformed:{name}",))

    def test_amendments_that_break_the_rules_are_malformed(self) -> None:
        ok = {"path": "lib/a.py", "kind": "unchanged", "reason": "r", "timestamp": WHEN}
        new = {"path": "docs/x.md", "kind": "reach", "reason": "r", "timestamp": WHEN}
        for bad in ([{**new, "path": "../x"}], [{**new, "kind": "other"}], [{**ok, "timestamp": 5}], [new, new], [{**ok, "path": "docs/x.md"}]):
            with self.subTest(bad):
                self.assertEqual(check(record(amendments=bad)).reasons, ("malformed:amendments",))

    def test_an_unchanged_reason_may_name_a_path_added_by_an_earlier_amendment(self) -> None:
        amendments = [{"path": "docs/x.md", "kind": "reach", "reason": "names f", "timestamp": WHEN}, {"path": "docs/x.md", "kind": "unchanged", "reason": "no edit needed", "timestamp": WHEN}]
        self.assertEqual(check(record(amendments=amendments)).status, "accepted")

    def test_two_malformed_fields_are_listed_in_record_order(self) -> None:
        self.assertEqual(check(record(scan_id="bad id", minimal_change="")).reasons, ("malformed:scan_id", "malformed:minimal_change"))

    def test_the_kind_of_garbage_is_named(self) -> None:
        self.assertEqual((check(5).reasons, check({}).reasons), (("malformed:record",), ("malformed:keys",)))

    def test_wrong_keys_hide_every_other_problem(self) -> None:
        rec = record()
        del rec["minimal_change"]
        self.assertEqual(check(rec).reasons, ("malformed:keys",))

    def test_a_malformed_record_is_invalid_even_when_the_change_is_within_the_reach_list(self) -> None:
        self.assertEqual(check(record(reach_list=[])).status, "invalid")


class ReproduceTests(unittest.TestCase):
    def test_a_record_that_does_not_match_the_base_is_invalid(self) -> None:
        cases = {
            "base-snapshot-mismatch": record(base_snapshot=sha(b"another base")),
            "work-package-mismatch": record(work_package_id="wp-2"),
            "file-hash-mismatch:lib/a.py": record(files_read=[{"path": "lib/a.py", "sha256": sha(b"stale")}] + record()["files_read"][1:]),
            "file-not-in-base:lib/ghost.py": record(files_read=record()["files_read"] + [{"path": "lib/ghost.py", "sha256": sha(b"g")}]),
            "search-count:1": record(searches=[{"pattern": r"\bf\b", "scope": "**/*.py", "count": 2, "result_sha256": hits_sha(F_HITS)}]),
            "search-result:1": record(searches=[{"pattern": r"\bf\b", "scope": "**/*.py", "count": 3, "result_sha256": hits_sha(["lib/a.py:1"])}]),
            "search-pattern:1": record(searches=[{"pattern": "(", "scope": "**", "count": 0, "result_sha256": hits_sha([])}]),
        }
        for reason, rec in cases.items():
            with self.subTest(reason):
                got = check(rec)
                self.assertEqual((got.status, got.reasons, got.comparison), ("invalid", (reason,), None))
                self.assertEqual(got.record_sha256, digest(rec))

    def test_reproduction_problems_are_listed_in_sorted_order(self) -> None:
        got = check(record(work_package_id="wp-9", files_read=[{"path": "lib/a.py", "sha256": sha(b"stale")}] + record()["files_read"][1:]))
        self.assertEqual(got.reasons, ("file-hash-mismatch:lib/a.py", "work-package-mismatch"))

    def test_the_second_search_is_numbered_two(self) -> None:
        searches = record()["searches"] + [{"pattern": "hello", "scope": "**/*.md", "count": 5, "result_sha256": hits_sha(["docs/x.md:1"])}]
        self.assertEqual(check(record(searches=searches)).reasons, ("search-count:2",))

    def test_every_reason_is_listed_once_in_sorted_order(self) -> None:
        got = check(record(base_snapshot=sha(b"x"), work_package_id="wp-9"))
        self.assertEqual(got.reasons, ("base-snapshot-mismatch", "work-package-mismatch"))

    def test_an_invalid_record_outranks_a_comparison_problem(self) -> None:
        got = check(record(base_snapshot=sha(b"x")), Patch({"docs/x.md": Change(BASE.files["docs/x.md"], b"y\n")}))
        self.assertEqual(got.status, "invalid")
        self.assertNotIn("outside:docs/x.md", got.reasons)


class ComparisonTests(unittest.TestCase):
    def test_a_path_outside_the_reach_list_needs_evidence(self) -> None:
        changes = Patch({**dict(minimal().changes), "docs/x.md": Change(BASE.files["docs/x.md"], b"hello g\n")})
        got = check(record(), changes)
        self.assertEqual((got.status, got.reasons, got.comparison), ("needs-evidence", ("outside:docs/x.md",), "outside"))

    def test_an_unrequested_extra_file_is_outside_too(self) -> None:
        changes = Patch({**dict(minimal().changes), "lib/extra_feature.py": Change(None, b"x = 1\n")})
        got = check(record(), changes)
        self.assertEqual((got.status, got.reasons), ("needs-evidence", ("outside:lib/extra_feature.py",)))

    def test_a_reach_list_path_left_unchanged_with_no_reason_needs_evidence(self) -> None:
        for omitted in ("lib/b.py", "tests/test_a.py"):
            with self.subTest(omitted):
                changes = Patch({n: c for n, c in minimal().changes.items() if n != omitted})
                got = check(record(), changes)
                self.assertEqual((got.status, got.reasons, got.comparison), ("needs-evidence", (f"unchanged-unexplained:{omitted}",), "unchanged-unexplained"))

    def test_an_amendment_with_a_reason_explains_an_unchanged_path(self) -> None:
        amendments = [{"path": "tests/test_a.py", "kind": "unchanged", "reason": "the existing test already covers it", "timestamp": WHEN}]
        changes = Patch({n: c for n, c in minimal().changes.items() if n != "tests/test_a.py"})
        got = check(record(amendments=amendments), changes)
        self.assertEqual((got.status, got.comparison), ("accepted", "within"))

    def test_an_amendment_adds_a_path_to_the_reach_list(self) -> None:
        changes = Patch({**dict(minimal().changes), "docs/x.md": Change(BASE.files["docs/x.md"], b"hello g\n")})
        amendments = [{"path": "docs/x.md", "kind": "reach", "reason": "the doc names f", "timestamp": WHEN}]
        got = check(record(files_read=record()["files_read"] + [{"path": "docs/x.md", "sha256": BASE.files["docs/x.md"]}], amendments=amendments), changes)
        self.assertEqual((got.status, got.comparison), ("accepted", "within"))

    def test_a_reach_amendment_does_not_explain_why_its_path_stays_unchanged(self) -> None:
        amendments = [{"path": "docs/x.md", "kind": "reach", "reason": "names f", "timestamp": WHEN}]
        got = check(record(amendments=amendments))
        self.assertEqual((got.status, got.reasons), ("needs-evidence", ("unchanged-unexplained:docs/x.md",)))

    def test_an_unexplained_amendment_never_hides_a_second_problem(self) -> None:
        amendments = [{"path": "lib/b.py", "kind": "unchanged", "reason": "no caller change needed", "timestamp": WHEN}]
        changes = Patch({"lib/a.py": minimal().changes["lib/a.py"], "docs/x.md": Change(BASE.files["docs/x.md"], b"z\n")})
        got = check(record(amendments=amendments), changes)
        self.assertEqual(got.reasons, ("outside:docs/x.md", "unchanged-unexplained:tests/test_a.py"))
        self.assertEqual(got.comparison, "outside")

    def test_a_path_spelled_in_another_case_is_outside_the_reach_list(self) -> None:
        scan = record(reach_list=[{"path": "LIB/A.PY", "reason": "the function"}], files_read=[], searches=[])
        got = check(scan, Patch({"lib/a.py": Change(BASE.files["lib/a.py"], b"x\n")}))
        self.assertEqual(got.reasons, ("outside:lib/a.py", "unchanged-unexplained:LIB/A.PY"))

    def test_a_changed_file_that_was_never_read_needs_evidence(self) -> None:
        scan = record(files_read=record()["files_read"][1:])
        got = check(scan)
        self.assertEqual((got.status, got.reasons, got.comparison), ("needs-evidence", ("unread:lib/a.py",), "within"))

    def test_a_scan_that_reaches_everything_still_needs_a_change_to_match_it(self) -> None:
        got = check(record(), Patch({"lib/a.py": minimal().changes["lib/a.py"]}))
        self.assertEqual(got.reasons, ("unchanged-unexplained:lib/b.py", "unchanged-unexplained:tests/test_a.py"))


class AmendTests(unittest.TestCase):
    def test_an_amendment_is_appended_and_the_old_ones_are_kept(self) -> None:
        one = amend(record(), path="lib/b.py", kind="unchanged", reason="no caller change", timestamp=WHEN)
        two = amend(one, path="tests/test_a.py", kind="unchanged", reason="already covered", timestamp="2026-12-05T10:00:00Z")
        self.assertEqual([a["path"] for a in two["amendments"]], ["lib/b.py", "tests/test_a.py"])
        self.assertEqual(len(one["amendments"]), 1)

    def test_the_original_record_is_not_changed(self) -> None:
        scan = record()
        amend(scan, path="lib/b.py", kind="unchanged", reason="r", timestamp=WHEN)
        self.assertEqual(scan, record())

    def test_an_amended_record_verifies_and_no_longer_matches_an_earlier_verdict(self) -> None:
        scan = record()
        changes = Patch({n: c for n, c in minimal().changes.items() if n != "lib/b.py"})
        first = check(scan, changes)
        self.assertEqual(first.status, "needs-evidence")
        fixed = amend(scan, path="lib/b.py", kind="unchanged", reason="no caller change", timestamp=WHEN)
        second = check(fixed, changes)
        self.assertEqual(second.status, "accepted")
        self.assertFalse(verdict_matches(first, fixed))
        self.assertTrue(verdict_matches(second, fixed))

    def test_a_bad_amendment_is_refused(self) -> None:
        good = dict(path="lib/b.py", kind="unchanged", reason="r", timestamp=WHEN)
        for bad in ({**good, "kind": "other"}, {**good, "reason": ""}, {**good, "timestamp": "yesterday"}, {**good, "path": "lib/zzz.py"}, {**good, "path": "../x"}, {**good, "kind": "reach", "path": "lib/a.py"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                amend(record(), **bad)
        with self.assertRaises(ValueError):
            amend({"scan_id": "x"}, **good)  # type: ignore[arg-type]
        for not_a_record in (5, None, [], "scan"):
            with self.subTest(not_a_record), self.assertRaises(ValueError):
                amend(not_a_record, **good)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            amend(record(), **{**good, "path": "../x", "kind": "reach"})


class RealTreeTests(unittest.TestCase):
    def test_a_patch_made_by_the_workspace_module_verifies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, worker = Path(tmp, "root"), Path(tmp, "worker")
            for name, data in FILES.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            base = snapshot(root)
            self.assertEqual(base.digest, BASE.digest)
            materialize(base, root, worker)
            (worker / "lib/a.py").write_bytes(b"def f():\n    return 2\n")
            (worker / "lib/b.py").write_bytes(b"from a import f\nf() + 0\n")
            (worker / "tests/test_a.py").write_bytes(b"import a\nassert a.f() == 2\n")
            made = diff(base, worker, scope=["lib/a.py", "lib/b.py", "tests/test_a.py"])
            self.assertEqual(verify(record(), FILES, made, work_package=WP).status, "accepted")

    def test_verify_does_not_touch_the_disk(self) -> None:
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                check(record())
                self.assertEqual(os.listdir(tmp), [])
            finally:
                os.chdir(cwd)


class MisuseTests(unittest.TestCase):
    def test_a_caller_that_passes_the_wrong_kind_of_thing_gets_a_value_error(self) -> None:
        for files, changes, wp in (({"a": "text"}, minimal(), WP), (5, minimal(), WP), ({1: b"x"}, minimal(), WP), (FILES, {"a": 1}, WP), (FILES, minimal(), ""), (FILES, minimal(), "bad id"), (FILES, minimal(), 5)):
            with self.subTest(files=files, wp=wp), self.assertRaises(ValueError):
                verify(record(), files, changes, work_package=wp)  # type: ignore[arg-type]


class VerdictTests(unittest.TestCase):
    def test_a_verdict_is_a_value(self) -> None:
        self.assertEqual(Verdict("accepted", (), "within", sha(b"x")), Verdict("accepted", (), "within", sha(b"x")))


if __name__ == "__main__":
    unittest.main()
