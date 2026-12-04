# SPDX-License-Identifier: AGPL-3.0-or-later
"""Security triggers, fail-closed checking, loosening and the review gate: HIVESOS.md section 7.5, runtime eval RT-24 on fixtures."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from hivesos.security import (
    Check, FileDiff, Gate, Match, Policy, PolicyError, Review, adjudicator_for, check, check_adjudication, diff_trees, glob_match, load_policy, loosening,
    loosening_problems, review_gate,
)
from tests.records import sha

REAL = Path(__file__).resolve().parent.parent / "policies" / "security-triggers.json"
SNAP, OLD = sha(b"final snapshot"), sha(b"an older snapshot")
SELF = "policies/security-triggers.json"


def policy_doc(**over):  # type: ignore[no-untyped-def]
    doc = {
        "version": 1,
        "triggers": [
            {"id": "state", "category": "state store", "paths": ["lib/store.py", "lib/state/**"], "content": [{"pattern": r"fencing|shell\s*=\s*True", "in": ["**/*.py"]}]},
            {"id": "ci", "category": "ci", "paths": [".github/**"], "content": []},
            {"id": "self", "category": "the trigger policy itself", "paths": [SELF], "content": []},
        ],
    }
    doc.update(over)
    return doc


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, doc, name: str = "policy.json") -> Path:  # type: ignore[no-untyped-def]
        path = self.tmp / name
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8", newline="\n")
        return path

    def policy(self, **over) -> Policy:  # type: ignore[no-untyped-def]
        return load_policy(self.write(policy_doc(**over)))


class GlobTests(unittest.TestCase):
    def test_a_star_stays_inside_one_folder_and_two_stars_cross_folders(self) -> None:
        for pattern, path, want in (
            ("a/*.py", "a/b.py", True), ("a/*.py", "a/b/c.py", False), ("a/**", "a/b/c", True), ("a/**", "a", False), ("**", "x/y", True),
            ("**/*.py", "x.py", True), ("**/*.py", "a/b/x.py", True), ("**/*.py", "x.pyc", False),
            ("hivesos/**/adapter*.py", "hivesos/adapter_x.py", True), ("hivesos/**/adapter*.py", "hivesos/a/b/adapter_x.py", True), ("hivesos/**/adapter*.py", "other/adapter_x.py", False),
            ("a**b", "a/x/b", True), ("a?c", "abc", True), ("a?c", "a/c", False),
        ):
            with self.subTest(pattern=pattern, path=path):
                self.assertIs(glob_match(pattern, path), want)

    def test_matching_ignores_case_so_a_trigger_cannot_be_dodged_by_a_capital(self) -> None:
        self.assertTrue(glob_match("A/B.PY", "a/b.py"))
        self.assertTrue(glob_match(".github/**", ".GitHub/Workflows/CI.yml"))

    def test_regex_characters_in_a_glob_are_literal(self) -> None:
        self.assertTrue(glob_match("a+b.py", "a+b.py"))
        self.assertFalse(glob_match("a+b.py", "aab.py"))
        self.assertFalse(glob_match("a.py", "aXpy"))
        self.assertTrue(glob_match("a(1)[x].py", "a(1)[x].py"))

    def test_a_pattern_or_path_that_is_not_text_is_refused(self) -> None:
        for bad in ((5, "a"), ("a", 5), (None, "a"), ("", "a")):
            with self.subTest(bad), self.assertRaises(ValueError):
                glob_match(*bad)  # type: ignore[arg-type]


class PolicyTests(Tmp):
    def test_a_valid_policy_is_loaded_with_the_hash_of_its_file(self) -> None:
        path = self.write(policy_doc())
        policy = load_policy(path)
        self.assertEqual(policy.digest, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual((policy.version, [t.id for t in policy.triggers]), (1, ["state", "ci", "self"]))
        self.assertEqual(policy.triggers[0].paths, ("lib/store.py", "lib/state/**"))

    def test_the_shipped_policy_loads_and_covers_every_category_the_spec_names(self) -> None:
        policy = load_policy(REAL)
        text = " | ".join(t.category for t in policy.triggers).lower()
        for word in ("lease and state store", "broker and adapters", "process launch", "credential and secret handling", "sandbox and isolation", "billing and quota policy",
                     "hooks and install scripts", "ci workflows and release automation", "network access", "file permission changes", "the trigger policy itself"):
            self.assertIn(word, text)

    def test_a_missing_or_unreadable_file_is_named(self) -> None:
        with self.assertRaises(PolicyError) as caught:
            load_policy(self.tmp / "nope.json")
        self.assertEqual(caught.exception.reason, "policy-missing")
        with self.assertRaises(PolicyError) as caught:
            load_policy(self.tmp)  # a directory
        self.assertEqual(caught.exception.reason, "policy-unreadable")

    def test_a_policy_that_is_not_valid_is_refused_with_the_field_named(self) -> None:
        good = policy_doc()
        cases = {
            "json": "{not json",
            "encoding": None,
            "object": json.dumps([1]),
            "keys": {**good, "extra": 1},
            "version": {**good, "version": 2},
            "version-type": {**good, "version": True},
            "triggers": {**good, "triggers": []},
            "trigger": {**good, "triggers": ["x"]},
            "trigger-keys": {**good, "triggers": [{**good["triggers"][0], "extra": 1}]},
            "trigger-id": {**good, "triggers": [{**good["triggers"][0], "id": "bad id"}] + good["triggers"][1:]},
            "duplicate-id": {**good, "triggers": [good["triggers"][0], {**good["triggers"][1], "id": "state"}, good["triggers"][2]]},
            "category": {**good, "triggers": [{**good["triggers"][0], "category": ""}] + good["triggers"][1:]},
            "paths": {**good, "triggers": [{**good["triggers"][0], "paths": "lib/**"}] + good["triggers"][1:]},
            "path": {**good, "triggers": [{**good["triggers"][0], "paths": [5]}] + good["triggers"][1:]},
            "content": {**good, "triggers": [{**good["triggers"][0], "content": {"pattern": "x"}}] + good["triggers"][1:]},
            "content-entry": {**good, "triggers": [{**good["triggers"][0], "content": ["x"]}] + good["triggers"][1:]},
            "content-keys": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "x"}]}] + good["triggers"][1:]},
            "content-in": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "x", "in": []}]}] + good["triggers"][1:]},
            "content-in-type": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "x", "in": "**/*.py"}]}] + good["triggers"][1:]},
            "pattern": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "(", "in": ["**/*.py"]}]}] + good["triggers"][1:]},
            "pattern-long": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "a" * 201, "in": ["**/*.py"]}]}] + good["triggers"][1:]},
            "pattern-empty": {**good, "triggers": [{**good["triggers"][0], "content": [{"pattern": "", "in": ["**/*.py"]}]}] + good["triggers"][1:]},
            "empty-trigger": {**good, "triggers": [{**good["triggers"][0], "paths": [], "content": []}] + good["triggers"][1:]},
            "self-trigger": {**good, "triggers": good["triggers"][:2]},
        }
        for name, doc in cases.items():
            path = self.tmp / f"{name}.json"
            if name == "encoding":
                path.write_bytes(b'{"version": 1, "x": "\xff"}')
            else:
                path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8", newline="\n")
            with self.subTest(name), self.assertRaises(PolicyError) as caught:
                load_policy(path)
            self.assertEqual(caught.exception.reason, f"policy-invalid:{name}" if name not in ("json", "encoding") else f"policy-invalid:{name}")

    def test_fields_of_the_wrong_kind_are_refused_and_never_crash_the_loader(self) -> None:
        good = policy_doc()

        def with_trigger(**over):  # type: ignore[no-untyped-def]
            return {**good, "triggers": [{**good["triggers"][0], **over}] + good["triggers"][1:]}

        cases = {
            "pattern": with_trigger(content=[{"pattern": 5, "in": ["**/*.py"]}]),
            "path": with_trigger(paths=[""]),
            "content-keys": with_trigger(content=[{"pattern": "x", "in": ["**/*.py"], "extra": 1}]),
            "content-in": with_trigger(content=[{"pattern": "x", "in": [""]}]),
        }
        for reason, doc in cases.items():
            with self.subTest(reason, doc=doc), self.assertRaises(PolicyError) as caught:
                load_policy(self.write(doc))
            self.assertEqual(caught.exception.reason, f"policy-invalid:{reason}")

    def test_a_trigger_with_only_paths_or_only_content_is_valid(self) -> None:
        only_paths = {"id": "p", "category": "c", "paths": ["a/**"], "content": []}
        only_content = {"id": "q", "category": "c", "paths": [], "content": [{"pattern": "x", "in": ["**/*.py"]}]}
        policy = self.policy(triggers=[only_paths, only_content, policy_doc()["triggers"][2]])
        self.assertEqual([t.id for t in policy.triggers], ["p", "q", "self"])


class DiffTests(unittest.TestCase):
    def test_changed_added_and_removed_files_give_their_changed_lines(self) -> None:
        old = {"a.py": b"one\ntwo\nthree\n", "gone.py": b"x\ny\n", "same.py": b"s\n"}
        new = {"a.py": b"one\nTWO\nthree\nfour\n", "made.py": b"m\n", "same.py": b"s\n"}
        got = {d.path: d for d in diff_trees(old, new)}
        self.assertEqual(sorted(got), ["a.py", "gone.py", "made.py"])
        self.assertEqual((got["a.py"].added, got["a.py"].removed), (("TWO", "four"), ("two",)))
        self.assertEqual((got["gone.py"].added, got["gone.py"].removed), ((), ("x", "y")))
        self.assertEqual((got["made.py"].added, got["made.py"].removed), (("m",), ()))

    def test_the_result_is_sorted_by_path(self) -> None:
        got = diff_trees({}, {"b": b"1", "a": b"1", "c": b"1"})
        self.assertEqual([d.path for d in got], ["a", "b", "c"])

    def test_a_binary_file_has_a_path_and_no_lines(self) -> None:
        got = diff_trees({"x.bin": b"\x00\x01"}, {"x.bin": b"\x00\x02\xff"})
        self.assertEqual([(d.path, d.added, d.removed) for d in got], [("x.bin", (), ())])

    def test_windows_line_endings_do_not_make_every_line_a_change(self) -> None:
        got = diff_trees({"a.txt": b"one\r\ntwo\r\n"}, {"a.txt": b"one\r\nTWO\r\n"})
        self.assertEqual((got[0].added, got[0].removed), (("TWO",), ("two",)))

    def test_bytes_that_are_not_utf8_never_raise(self) -> None:
        got = diff_trees({}, {"a.txt": b"caf\xff\nok\n"})
        self.assertEqual(got[0].added, ("caf\ufffd", "ok"))

    def test_no_change_gives_no_diff(self) -> None:
        self.assertEqual(diff_trees({"a": b"1"}, {"a": b"1"}), [])


def diff(path: str, added=(), removed=()) -> FileDiff:  # type: ignore[no-untyped-def]
    return FileDiff(path, tuple(added), tuple(removed))


class CheckTests(Tmp):
    """RT-24 against the shipped policy: the sensitive changes match by code, the docs fix does not."""

    def real(self, *diffs, **kw) -> Check:  # type: ignore[no-untyped-def]
        return check(REAL, list(diffs), **kw)

    def ids(self, result: Check) -> set[str]:
        return {m.trigger for m in result.matches}

    def test_an_edit_to_a_lease_path_matches_by_path(self) -> None:
        got = self.real(diff("hivesos/store.py", added=["x = 1"]))
        self.assertTrue(got.sensitive)
        self.assertIn(Match("lease-state-store", "lease and state store", "hivesos/store.py", "path", "hivesos/store.py"), got.matches)
        self.assertEqual(got.reasons, ())
        self.assertEqual(got.policy_sha256, hashlib.sha256(REAL.read_bytes()).hexdigest())

    def test_a_shell_invocation_added_to_an_adapter_matches_by_path_and_by_content(self) -> None:
        got = self.real(diff("hivesos/adapters/codex.py", added=["subprocess.run(cmd, shell=True)"]))
        self.assertTrue({"broker-adapters", "process-launch"} <= self.ids(got))
        kinds = {(m.trigger, m.kind) for m in got.matches}
        self.assertIn(("broker-adapters", "path"), kinds)
        self.assertIn(("process-launch", "content"), kinds)

    def test_an_edit_to_a_ci_workflow_matches(self) -> None:
        got = self.real(diff(".github/workflows/ci.yml", added=["- run: echo hi"]))
        self.assertTrue(got.sensitive)
        self.assertIn("ci-release", self.ids(got))

    def test_an_edit_to_the_trigger_policy_matches_itself(self) -> None:
        got = self.real(diff(SELF, removed=['    "hivesos/store.py",']))
        self.assertIn("trigger-policy", self.ids(got))
        self.assertTrue(got.sensitive)

    def test_a_docs_only_typo_fix_does_not_match_even_when_it_names_a_risky_word(self) -> None:
        got = self.real(diff("docs/guide.md", added=["the teh fix"], removed=["the the fix"]), diff("README.md", added=["token password credential chmod shell=True socket"]))
        self.assertEqual((got.sensitive, got.matches, got.reasons), (False, (), ()))

    def test_a_risky_word_in_a_code_file_matches_by_content_and_in_removed_lines_too(self) -> None:
        for line, trigger in (("os.chmod(p, 0o600)", "file-permissions"), ("import socket", "network-access"), ("os.system(cmd)", "process-launch")):
            for kw in ({"added": [line]}, {"removed": [line]}):
                with self.subTest(line=line, kw=kw):
                    self.assertIn(trigger, self.ids(self.real(diff("hivesos/foo.py", **kw))))

    def test_a_risky_word_in_a_non_code_file_does_not_match(self) -> None:
        self.assertFalse(self.real(diff("notes.txt", added=["os.chmod(p, 0o600)"])).sensitive)

    def test_an_unreadable_or_missing_policy_fails_closed_with_the_reason_recorded(self) -> None:
        for path, reason in ((self.tmp / "nope.json", "policy-missing"), (self.tmp, "policy-unreadable"), (self.write("{bad"), "policy-invalid:json")):
            with self.subTest(reason):
                got = check(path, [diff("docs/guide.md", added=["typo"])])
                self.assertEqual((got.sensitive, got.matches, got.reasons, got.policy_sha256), (True, (), (reason,), None))

    def test_a_policy_failure_keeps_the_marks_in_the_reasons(self) -> None:
        got = check(self.tmp / "nope.json", [], marked_by=["opus-auditor", "owner"])
        self.assertEqual((got.sensitive, got.reasons), (True, ("policy-missing", "marked:opus-auditor", "marked:owner")))

    def test_content_patterns_ignore_case(self) -> None:
        self.assertIn("lease-state-store", self.ids(self.real(diff("lib/x.py", added=["Fencing_Token = 1"]))))

    def test_a_diff_that_cannot_be_read_fails_closed(self) -> None:
        for bad in (None, "text", [None], [("a", (), ())], 5, [FileDiff(5, (), ())]):  # type: ignore[arg-type]
            with self.subTest(bad):
                got = check(REAL, bad)  # type: ignore[arg-type]
                self.assertEqual((got.sensitive, got.reasons), (True, ("diff-unreadable",)))

    def test_a_check_that_crashes_fails_closed_and_never_raises(self) -> None:
        bad = FileDiff("x.py", (5,), ())  # type: ignore[arg-type]
        got = check(REAL, [bad])
        self.assertEqual((got.sensitive, got.reasons), (True, ("check-error",)))

    def test_the_owner_an_auditor_or_a_judge_can_mark_a_change_sensitive(self) -> None:
        got = self.real(diff("docs/guide.md", added=["typo"]), marked_by=["owner", "opus-auditor"])
        self.assertEqual((got.sensitive, got.matches, got.reasons), (True, (), ("marked:opus-auditor", "marked:owner")))
        for bad in ("owner", [""], [5]):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.real(diff("a.txt"), marked_by=bad)  # type: ignore[arg-type]

    def test_matches_are_listed_once_sorted_and_the_same_every_time(self) -> None:
        d = [diff("hivesos/store.py", added=["fencing token", "fencing again"]), diff("hivesos/broker.py", added=["x"])]
        first, second = self.real(*d), self.real(*reversed(d))
        self.assertEqual(first.matches, second.matches)
        self.assertEqual(list(first.matches), sorted(set(first.matches), key=lambda m: (m.trigger, m.path, m.kind, m.pattern)))

    def test_an_empty_diff_is_not_sensitive(self) -> None:
        got = self.real()
        self.assertEqual((got.sensitive, got.matches, got.reasons), (False, (), ()))

    def test_a_custom_policy_matches_what_it_declares(self) -> None:
        path = self.write(policy_doc())
        got = check(path, [diff("lib/state/x.dat"), diff("lib/other.py", added=["shell = True"]), diff("lib/other.py", added=["nothing"])])
        self.assertEqual({(m.trigger, m.kind, m.path) for m in got.matches}, {("state", "path", "lib/state/x.dat"), ("state", "content", "lib/other.py")})

    def test_content_matches_only_files_in_the_triggers_scope(self) -> None:
        path = self.write(policy_doc())
        self.assertFalse(check(path, [diff("lib/other.txt", added=["fencing"])]).sensitive)
        self.assertTrue(check(path, [diff("lib/other.py", added=["fencing"])]).sensitive)

    def test_a_policy_object_can_be_passed_instead_of_a_path(self) -> None:
        policy = self.policy()
        got = check(policy, [diff("lib/store.py")])
        self.assertEqual((got.sensitive, got.policy_sha256), (True, policy.digest))


class LooseningTests(Tmp):
    def doc(self, **trigger) -> dict:  # type: ignore[type-arg]
        base = policy_doc()
        base["triggers"][0] = {**base["triggers"][0], **trigger}
        return base

    def load(self, doc, name) -> Policy:  # type: ignore[no-untyped-def]
        return load_policy(self.write(doc, name))

    def test_the_same_policy_or_a_stricter_one_is_not_a_loosening(self) -> None:
        old = self.load(policy_doc(), "old.json")
        self.assertEqual(loosening(old, old), [])
        wider = self.doc(paths=["lib/store.py", "lib/state/**", "lib/new/**"], content=[
            {"pattern": r"fencing|shell\s*=\s*True", "in": ["**/*.py", "**/*.sh"]}, {"pattern": "another", "in": ["**/*.py"]}])
        self.assertEqual(loosening(old, self.load(wider, "wider.json")), [])  # a new path, a wider scope and a new pattern only add
        rewritten = self.doc(content=[{"pattern": r"fencing|shell\s*=\s*True|new", "in": ["**/*.py"]}])
        self.assertEqual(loosening(old, self.load(rewritten, "rewritten.json")), ["patterns-narrowed:state"])  # the old pattern text is gone: fail closed

    def test_a_reordered_policy_is_not_a_loosening(self) -> None:
        doc = policy_doc()
        doc["triggers"] = list(reversed(doc["triggers"]))
        doc["triggers"][2] = {**doc["triggers"][2], "paths": list(reversed(doc["triggers"][2]["paths"]))}
        self.assertEqual(loosening(self.load(policy_doc(), "a.json"), self.load(doc, "b.json")), [])

    def test_a_removed_trigger_path_pattern_or_scope_is_a_loosening(self) -> None:
        old = self.load(policy_doc(), "old.json")
        removed_trigger = policy_doc()
        removed_trigger["triggers"] = [t for t in removed_trigger["triggers"] if t["id"] != "ci"]
        cases = {
            "trigger-removed:ci": removed_trigger,
            "paths-narrowed:state": self.doc(paths=["lib/store.py"]),
            "patterns-narrowed:state": self.doc(content=[{"pattern": r"fencing", "in": ["**/*.py"]}]),
            "scope-narrowed:state": self.doc(content=[{"pattern": r"fencing|shell\s*=\s*True", "in": ["lib/**"]}]),
        }
        for reason, doc in cases.items():
            with self.subTest(reason):
                self.assertIn(reason, loosening(old, self.load(doc, f"{reason.split(':')[0]}.json")))

    def test_every_reason_is_listed_once_in_sorted_order(self) -> None:
        two = [{"pattern": "fencing", "in": ["**/*.py"]}, {"pattern": "shell", "in": ["**/*.py"]}]
        old_doc = policy_doc()
        old_doc["triggers"][0] = {**old_doc["triggers"][0], "content": two}
        new_doc = policy_doc()
        new_doc["triggers"] = [t for t in new_doc["triggers"] if t["id"] != "ci"]
        new_doc["triggers"][0] = {**new_doc["triggers"][0], "paths": ["lib/store.py"], "content": [{"pattern": "fencing", "in": ["lib/**"]}]}
        got = loosening(self.load(old_doc, "old.json"), self.load(new_doc, "new.json"))
        self.assertEqual(got, ["paths-narrowed:state", "patterns-narrowed:state", "scope-narrowed:state", "trigger-removed:ci"])

    def test_a_loosening_needs_the_owners_recorded_approval_of_that_exact_policy(self) -> None:
        old = self.load(policy_doc(), "old.json")
        new = self.load(self.doc(paths=["lib/store.py"]), "new.json")
        self.assertEqual(loosening_problems(old, new, approved=set()), ["needs-owner-approval", "paths-narrowed:state"])
        self.assertEqual(loosening_problems(old, new, approved={new.digest}), [])
        self.assertEqual(loosening_problems(old, new, approved={old.digest}), ["needs-owner-approval", "paths-narrowed:state"])
        self.assertEqual(loosening_problems(old, old, approved=set()), [])

    def test_approvals_must_be_hashes(self) -> None:
        old = self.load(policy_doc(), "old.json")
        for bad in ("abc", [5], 5, ["abc"], {"A" * 64}):
            with self.subTest(bad), self.assertRaises(ValueError):
                loosening_problems(old, old, approved=bad)  # type: ignore[arg-type]


class ReviewGateTests(unittest.TestCase):
    sensitive = Check(True, (Match("ci-release", "ci", ".github/ci.yml", "path", ".github/**"),), (), sha(b"policy"))
    plain = Check(False, (), (), sha(b"policy"))

    def reviews(self, *roles: str, snapshot: str = SNAP, status: str = "completed") -> list[Review]:
        return [Review(role, f"inv-{role}", snapshot, status) for role in roles]

    def test_a_change_that_is_not_sensitive_needs_no_security_review(self) -> None:
        self.assertEqual(review_gate(self.plain, [], snapshot=SNAP), Gate("ok", ()))

    def test_the_security_auditor_runs_in_addition_to_both_primary_auditors_on_the_exact_snapshot(self) -> None:
        self.assertEqual(review_gate(self.sensitive, self.reviews("opus-auditor", "sol-auditor", "security-auditor"), snapshot=SNAP), Gate("ok", ()))

    def test_no_security_review_blocks(self) -> None:
        got = review_gate(self.sensitive, self.reviews("opus-auditor", "sol-auditor"), snapshot=SNAP)
        self.assertEqual(got, Gate("BLOCKED", ("security-review-missing",)))

    def test_a_security_review_of_an_older_snapshot_is_stale(self) -> None:
        got = review_gate(self.sensitive, self.reviews("opus-auditor", "sol-auditor") + self.reviews("security-auditor", snapshot=OLD), snapshot=SNAP)
        self.assertEqual(got, Gate("BLOCKED", ("security-review-stale",)))

    def test_an_unavailable_security_auditor_is_blocked_and_never_replaced_by_another_role(self) -> None:
        reviews = self.reviews("opus-auditor", "sol-auditor", "astra-judge", "fable-judge", "general-worker") + self.reviews("security-auditor", status="blocked")
        self.assertEqual(review_gate(self.sensitive, reviews, snapshot=SNAP), Gate("BLOCKED", ("security-review-blocked",)))

    def test_another_role_never_stands_in(self) -> None:
        got = review_gate(self.sensitive, self.reviews("opus-auditor", "sol-auditor", "astra-judge", "fable-judge"), snapshot=SNAP)
        self.assertEqual(got, Gate("BLOCKED", ("security-review-missing",)))

    def test_both_primary_auditors_are_still_required(self) -> None:
        got = review_gate(self.sensitive, self.reviews("security-auditor", "sol-auditor"), snapshot=SNAP)
        self.assertEqual(got, Gate("BLOCKED", ("primary-review-missing:opus-auditor",)))
        got = review_gate(self.sensitive, self.reviews("security-auditor"), snapshot=SNAP)
        self.assertEqual(got.reasons, ("primary-review-missing:opus-auditor", "primary-review-missing:sol-auditor"))

    def test_a_primary_review_of_another_snapshot_or_one_that_did_not_complete_does_not_count(self) -> None:
        reviews = self.reviews("security-auditor") + self.reviews("opus-auditor", snapshot=OLD) + self.reviews("sol-auditor", status="blocked")
        self.assertEqual(review_gate(self.sensitive, reviews, snapshot=SNAP).reasons, ("primary-review-missing:opus-auditor", "primary-review-missing:sol-auditor"))

    def test_a_blocked_review_of_an_older_snapshot_is_stale_not_blocked(self) -> None:
        reviews = self.reviews("opus-auditor", "sol-auditor") + self.reviews("security-auditor", snapshot=OLD, status="blocked")
        self.assertEqual(review_gate(self.sensitive, reviews, snapshot=SNAP), Gate("BLOCKED", ("security-review-stale",)))

    def test_every_missing_review_is_listed_in_sorted_order(self) -> None:
        self.assertEqual(review_gate(self.sensitive, [], snapshot=SNAP).reasons,
                         ("primary-review-missing:opus-auditor", "primary-review-missing:sol-auditor", "security-review-missing"))

    def test_a_completed_review_on_the_snapshot_wins_over_an_earlier_blocked_one(self) -> None:
        reviews = self.reviews("opus-auditor", "sol-auditor", "security-auditor") + self.reviews("security-auditor", status="blocked")
        self.assertEqual(review_gate(self.sensitive, reviews, snapshot=SNAP), Gate("ok", ()))

    def test_a_check_that_failed_closed_needs_the_review_too(self) -> None:
        failed = Check(True, (), ("policy-missing",), None)
        self.assertEqual(review_gate(failed, self.reviews("opus-auditor", "sol-auditor"), snapshot=SNAP), Gate("BLOCKED", ("security-review-missing",)))

    def test_bad_reviews_are_refused(self) -> None:
        for bad in ([Review("security-auditor", "bad id", SNAP, "completed")], [Review("security-auditor", "inv", "abc", "completed")],
                    [Review("security-auditor", "inv", SNAP, "done")], [Review("", "inv", SNAP, "completed")], ["security-auditor"], "security-auditor", 5, None):
            with self.subTest(bad), self.assertRaises(ValueError):
                review_gate(self.sensitive, bad, snapshot=SNAP)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            review_gate(self.sensitive, [], snapshot="abc")


class AdjudicationTests(unittest.TestCase):
    def test_a_security_finding_goes_to_a_judge_of_the_opposite_provider(self) -> None:
        self.assertEqual(adjudicator_for("security-auditor"), "fable-judge")  # the security auditor runs on Codex
        self.assertEqual(adjudicator_for("opus-auditor"), "astra-judge")  # Claude Code reviewed, so a Codex judge

    def test_a_judge_of_the_same_provider_is_refused(self) -> None:
        self.assertEqual(check_adjudication("security-auditor", "fable-judge"), [])
        self.assertEqual(check_adjudication("security-auditor", "astra-judge"), ["judge-same-provider"])
        self.assertEqual(check_adjudication("opus-auditor", "fable-judge"), ["judge-same-provider"])

    def test_an_unknown_role_or_a_role_that_is_not_a_judge_is_refused(self) -> None:
        for args in (("nobody", "fable-judge"), ("security-auditor", "nobody"), ("security-auditor", "sol-auditor")):
            with self.subTest(args), self.assertRaises(ValueError):
                check_adjudication(*args)
        with self.assertRaises(ValueError):
            adjudicator_for("nobody")


if __name__ == "__main__":
    unittest.main()
