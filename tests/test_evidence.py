# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical hashing, the eval lock and the evidence manifest: HIVESOS.md section 7, runtime evals RT-10 and RT-11 on fixtures."""
import copy
import hashlib
import os
import stat
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch as mock_patch

from hivesos import evidence, schema
from hivesos.evidence import build_manifest, canonical, digest, lock_hash, lock_problems, manifest_hash, seal, verify_manifest

SNAP = hashlib.sha256(b"candidate snapshot").hexdigest()
OTHER = hashlib.sha256(b"a newer revision").hexdigest()
ENV = "linux-x86_64 py3.13"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def eval_record(eval_id: str = "ev-1", **over):  # type: ignore[no-untyped-def]
    rec = {
        "schema_version": 1, "record_type": "eval", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:00:00Z",
        "producer_invocation": "inv-judge", "actual_model": "gpt-6.2-astra", "actual_effort": "high", "references": ["F-1"],
        "eval_id": eval_id, "finding_requirement_ids": ["F-1"], "objective": "the parser rejects an empty name",
        "test_kind": "deterministic command", "baseline": "fails on the base snapshot", "fixture_input_environment_versions": ["fixture v1"],
        "reproducible_steps_or_command": "python3 -m unittest tests.test_parser", "expected_result": "exit status 0, 12 tests", "threshold_tolerance": "none",
        "regression_requirements": ["the full suite passes"], "mandatory_flag": True, "evidence_requirements": ["raw output hash"],
        "safety_constraints": ["no network"], "approval_lock_hash": "0" * 64,
    }
    rec.update(over)
    return rec


class CanonicalTests(unittest.TestCase):
    def test_keys_are_sorted_and_nothing_is_padded(self) -> None:
        self.assertEqual(canonical({"b": [1, {"d": None, "c": True}], "a": "x"}), b'{"a":"x","b":[1,{"c":true,"d":null}]}')

    def test_the_same_content_in_another_key_order_has_the_same_digest(self) -> None:
        self.assertEqual(digest({"a": 1, "b": 2}), digest({"b": 2, "a": 1}))
        self.assertEqual(digest({"a": 1}), sha(b'{"a":1}'))

    def test_the_order_of_a_list_matters(self) -> None:
        self.assertNotEqual(digest([1, 2]), digest([2, 1]))

    def test_text_is_utf8_and_not_escaped(self) -> None:
        self.assertEqual(canonical({"k": "é☃"}), '{"k":"é☃"}'.encode("utf-8"))

    def test_a_boolean_is_not_a_number(self) -> None:
        self.assertNotEqual(digest({"a": True}), digest({"a": 1}))

    def test_what_has_no_single_canonical_form_is_refused(self) -> None:
        for bad in (1.5, float("nan"), {"a": 1.0}, [0.1], {1: "x"}, (1, 2), {"a": {"b": {3}}}, b"bytes", object()):
            with self.subTest(bad), self.assertRaises(ValueError):
                canonical(bad)

    def test_a_structure_too_deep_for_the_interpreter_is_refused_not_crashed(self) -> None:
        node: list = []  # type: ignore[type-arg]
        top = node
        for _ in range(20000):
            nxt: list = []  # type: ignore[type-arg]
            node.append(nxt)
            node = nxt
        with self.assertRaises(ValueError):
            canonical(top)

    def test_a_deep_structure_is_fine_and_a_cycle_is_refused(self) -> None:
        deep: list = []  # type: ignore[type-arg]
        node = deep
        for _ in range(50):
            nxt: list = []  # type: ignore[type-arg]
            node.append(nxt)
            node = nxt
        self.assertTrue(canonical(deep))
        loop: list = []  # type: ignore[type-arg]
        loop.append(loop)
        with self.assertRaises(ValueError):
            canonical(loop)


class LockTests(unittest.TestCase):
    def test_the_fixture_is_a_valid_eval_record(self) -> None:
        self.assertEqual(schema.validate_record(seal(eval_record())), [])

    def test_sealing_sets_the_lock_and_leaves_the_input_alone(self) -> None:
        rec = eval_record()
        sealed = seal(rec)
        self.assertEqual(rec["approval_lock_hash"], "0" * 64)
        self.assertEqual(sealed["approval_lock_hash"], lock_hash(rec))
        self.assertEqual(lock_problems(sealed), [])

    def test_a_sealed_copy_shares_nothing_with_the_input(self) -> None:
        rec = eval_record()
        sealed = seal(rec)
        sealed["references"].append("added later")
        self.assertEqual(rec["references"], ["F-1"])

    def test_a_record_with_a_float_is_a_problem_and_never_an_exception(self) -> None:
        sealed = seal(eval_record())
        self.assertEqual(lock_problems({**sealed, "threshold_tolerance": 1.5}), ["eval-lock-mismatch"])
        self.assertEqual(lock_problems({**sealed, "threshold_tolerance": float("nan")}), ["eval-lock-mismatch"])

    def test_the_lock_does_not_cover_itself(self) -> None:
        self.assertEqual(lock_hash(eval_record()), lock_hash(eval_record(approval_lock_hash="f" * 64)))

    def test_changing_any_field_breaks_the_lock(self) -> None:
        sealed = seal(eval_record())
        changed = {
            "snapshot_sha256": OTHER, "round": 2, "objective": "weaker", "baseline": "passes", "expected_result": "exit status 0", "threshold_tolerance": "any",
            "reproducible_steps_or_command": "true", "mandatory_flag": False, "regression_requirements": [], "evidence_requirements": [], "safety_constraints": [],
            "references": [], "eval_id": "ev-2", "root_id": "root-2", "test_kind": "inspection", "finding_requirement_ids": ["F-2"],
            "fixture_input_environment_versions": ["fixture v2"], "created_at": "2026-12-05T12:00:00Z", "producer_invocation": "inv-worker",
        }
        for field, value in changed.items():
            tampered = copy.deepcopy(sealed)
            tampered[field] = value
            with self.subTest(field):
                self.assertEqual(lock_problems(tampered), ["eval-lock-mismatch"])

    def test_an_added_or_removed_field_breaks_the_lock(self) -> None:
        sealed = seal(eval_record())
        extra = {**sealed, "note": "free the worker from the bar"}
        gone = {k: v for k, v in sealed.items() if k != "threshold_tolerance"}
        for rec in (extra, gone):
            self.assertEqual(lock_problems(rec), ["eval-lock-mismatch"])

    def test_a_record_with_no_lock_or_a_bad_lock_is_a_problem(self) -> None:
        sealed = seal(eval_record())
        missing = {k: v for k, v in sealed.items() if k != "approval_lock_hash"}
        self.assertEqual(lock_problems(missing), ["eval-lock-mismatch"])
        self.assertEqual(lock_problems({**sealed, "approval_lock_hash": 5}), ["eval-lock-mismatch"])
        self.assertEqual(lock_problems("not a record"), ["eval-lock-mismatch"])  # type: ignore[arg-type]

    def test_a_record_that_is_not_an_eval_cannot_be_sealed(self) -> None:
        for bad in ({**eval_record(), "record_type": "finding"}, "text", None):
            with self.subTest(bad), self.assertRaises(ValueError):
                seal(bad)  # type: ignore[arg-type]


class ManifestBase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {"out/ev-1.log": b"12 tests, 0 failures\n", "out/ev-2.log": b"3 checks passed\n"}
        for name, data in self.files.items():
            path = self.root.joinpath(*name.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.evals = {"ev-1": seal(eval_record("ev-1")), "ev-2": seal(eval_record("ev-2", objective="second"))}
        self.locked = {k: v["approval_lock_hash"] for k, v in self.evals.items()}
        self.entries = [
            {"evidence_id": "evd-1", "eval_id": "ev-1", "eval_hash": self.locked["ev-1"], "invocation_id": "inv-verifier", "path": "out/ev-1.log"},
            {"evidence_id": "evd-2", "eval_id": "ev-2", "eval_hash": self.locked["ev-2"], "invocation_id": "inv-verifier", "path": "out/ev-2.log"},
        ]
        self.manifest = self.build()

    def build(self, entries=None, **kw):  # type: ignore[no-untyped-def]
        args = dict(root_id="root-1", round=1, snapshot=SNAP, environment=ENV, entries=self.entries if entries is None else entries)
        args.update(kw)
        return build_manifest(self.root, **args)

    def verify(self, manifest=None, **kw) -> list[str]:  # type: ignore[no-untyped-def]
        manifest = self.manifest if manifest is None else manifest
        args = dict(claimed_hash=manifest_hash(manifest) if kw.pop("recompute", True) else kw.pop("claimed_hash"), artifact_root=self.root, snapshot=SNAP,
                    locked_evals=self.locked, runner_invocations={"inv-verifier"})
        args.update(kw)
        return verify_manifest(manifest, **args)


class BuildTests(ManifestBase):
    def test_the_manifest_lists_each_artifact_by_path_and_content_hash_in_the_order_given(self) -> None:
        self.assertEqual(
            self.manifest,
            {"manifest_version": 1, "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "environment_fingerprint": ENV,
             "entries": [{**self.entries[0], "sha256": sha(self.files["out/ev-1.log"])}, {**self.entries[1], "sha256": sha(self.files["out/ev-2.log"])}]},
        )

    def test_the_order_of_the_entries_is_part_of_the_hash(self) -> None:
        reordered = self.build(entries=list(reversed(self.entries)))
        self.assertNotEqual(manifest_hash(reordered), manifest_hash(self.manifest))

    def test_the_inputs_are_not_changed(self) -> None:
        self.assertNotIn("sha256", self.entries[0])

    def test_a_missing_or_unsafe_artifact_stops_the_build_and_says_which(self) -> None:
        for path, word in (("out/none.log", "missing"), ("out", "missing"), ("../escape.log", "unsafe"), ("/etc/hosts", "unsafe"), ("out//ev-1.log", "unsafe"),
                           ("out\\ev-1.log", "unsafe"), ("", "unsafe"), (5, "unsafe")):
            with self.subTest(path), self.assertRaisesRegex(ValueError, f"^artifact-{word}: "):
                self.build(entries=[{**self.entries[0], "path": path}])

    def test_a_file_that_cannot_be_read_stops_the_build_as_unsafe(self) -> None:
        with mock_patch("hivesos.evidence.open", side_effect=PermissionError, create=True), self.assertRaisesRegex(ValueError, "^artifact-unsafe: "):
            self.build()

    def test_a_link_in_the_path_stops_the_build(self) -> None:
        try:
            os.symlink(self.root / "out", self.root / "alias", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        with self.assertRaises(ValueError):
            self.build(entries=[{**self.entries[0], "path": "alias/ev-1.log"}])

    def test_an_entry_with_a_missing_or_extra_key_stops_the_build(self) -> None:
        gone = {k: v for k, v in self.entries[0].items() if k != "invocation_id"}
        for entry in (gone, {**self.entries[0], "note": "x"}, "text", None, 5):
            with self.subTest(entry), self.assertRaises(ValueError):
                self.build(entries=[entry])

    def test_an_empty_manifest_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.build(entries=[])


class VerifyTests(ManifestBase):
    def test_an_intact_manifest_has_no_problem(self) -> None:
        self.assertEqual(self.verify(), [])

    def test_a_tampered_artifact_is_rejected(self) -> None:
        (self.root / "out" / "ev-1.log").write_bytes(b"12 tests, 0 failures, edited\n")
        self.assertEqual(self.verify(), ["artifact-tampered:out/ev-1.log"])

    def test_a_missing_artifact_is_rejected(self) -> None:
        (self.root / "out" / "ev-2.log").unlink()
        self.assertEqual(self.verify(), ["artifact-missing:out/ev-2.log"])

    def test_a_manifest_edited_after_it_was_hashed_is_rejected(self) -> None:
        claimed = manifest_hash(self.manifest)
        edited = copy.deepcopy(self.manifest)
        edited["entries"][0]["sha256"] = sha(b"something that passes")
        (self.root / "out" / "ev-1.log").write_bytes(b"something that passes")  # even with the file matching the edit
        self.assertEqual(self.verify(edited, claimed_hash=claimed, recompute=False), ["manifest-hash-mismatch"])

    def test_evidence_from_an_older_snapshot_is_stale(self) -> None:
        self.assertEqual(self.verify(snapshot=OTHER), ["stale-snapshot"])

    def test_an_eval_that_is_not_locked_is_rejected(self) -> None:
        self.assertEqual(self.verify(locked_evals={"ev-1": self.locked["ev-1"]}), ["eval-unlocked:ev-2"])

    def test_an_eval_changed_since_it_was_locked_is_rejected(self) -> None:
        self.assertEqual(self.verify(locked_evals={**self.locked, "ev-2": sha(b"the weakened eval")}), ["eval-changed:ev-2"])

    def test_an_invocation_the_broker_did_not_record_is_rejected(self) -> None:
        self.assertEqual(self.verify(runner_invocations={"inv-other"}), ["runner-unknown:inv-verifier"])  # two entries, one problem, said once

    def test_evidence_a_worker_produced_is_provisional_and_rejected(self) -> None:
        worker = self.build(entries=[{**self.entries[0], "invocation_id": "inv-worker"}, self.entries[1]])
        self.assertEqual(self.verify(worker, runner_invocations={"inv-verifier"}, worker_invocations={"inv-worker"}), ["worker-evidence:evd-1"])  # one reason, not also "unknown"

    def test_a_repeated_evidence_id_is_rejected(self) -> None:
        dup = self.build(entries=[self.entries[0], {**self.entries[1], "evidence_id": "evd-1"}])
        self.assertEqual(self.verify(dup), ["duplicate-evidence:evd-1"])

    def test_every_problem_is_listed_sorted_and_once(self) -> None:
        (self.root / "out" / "ev-1.log").write_bytes(b"edited")
        (self.root / "out" / "ev-2.log").unlink()
        got = self.verify(snapshot=OTHER, locked_evals={"ev-1": self.locked["ev-1"]})
        self.assertEqual(got, sorted(set(got)))
        self.assertEqual(got, ["artifact-missing:out/ev-2.log", "artifact-tampered:out/ev-1.log", "eval-unlocked:ev-2", "stale-snapshot"])

    def test_a_path_that_leaves_the_root_is_never_read(self) -> None:
        outside = self.root.parent / f"{self.root.name}-secret.txt"
        outside.write_bytes(b"outside")
        self.addCleanup(outside.unlink)
        bad = copy.deepcopy(self.manifest)
        bad["entries"][0]["path"] = f"../{outside.name}"
        bad["entries"][0]["sha256"] = sha(b"outside")  # a manifest that points at a real file elsewhere, with the right hash
        self.assertEqual(self.verify(bad), [f"artifact-unsafe:../{outside.name}"])

    def test_a_link_in_an_artifact_path_is_unsafe_even_inside_the_root(self) -> None:
        try:
            os.symlink(self.root / "out", self.root / "alias", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks are not available here")
        bad = copy.deepcopy(self.manifest)
        bad["entries"][0]["path"] = "alias/ev-1.log"
        self.assertEqual(self.verify(bad), ["artifact-unsafe:alias/ev-1.log"])

    def test_a_malformed_manifest_is_named_and_not_read_further(self) -> None:
        cases = {
            "manifest_version": {**self.manifest, "manifest_version": 2},
            "manifest_version#bool": {**self.manifest, "manifest_version": True},
            "round#bool": {**self.manifest, "round": True},
            "round#zero": {**self.manifest, "round": 0},
            "entry-path": {**self.manifest, "entries": [{**self.manifest["entries"][0], "path": 5}]},
            "entry-invocation_id": {**self.manifest, "entries": [{**self.manifest["entries"][0], "invocation_id": "a b"}]},
            "entry-eval_id": {**self.manifest, "entries": [{**self.manifest["entries"][0], "eval_id": ""}]},
            "root_id": {**self.manifest, "root_id": "bad id"},
            "round": {**self.manifest, "round": 4},
            "snapshot_sha256": {**self.manifest, "snapshot_sha256": "abc"},
            "environment_fingerprint": {**self.manifest, "environment_fingerprint": ""},
            "entries": {**self.manifest, "entries": []},
            "keys": {**self.manifest, "extra": 1},
            "entry": {**self.manifest, "entries": ["text"]},
            "entry-keys": {**self.manifest, "entries": [{**self.manifest["entries"][0], "extra": 1}]},
            "entry-sha256": {**self.manifest, "entries": [{**self.manifest["entries"][0], "sha256": "short"}]},
            "entry-evidence_id": {**self.manifest, "entries": [{**self.manifest["entries"][0], "evidence_id": "a b"}]},
            "entry-eval_hash": {**self.manifest, "entries": [{**self.manifest["entries"][0], "eval_hash": "xyz"}]},
        }
        for name, manifest in cases.items():
            with self.subTest(name):
                got = verify_manifest(manifest, claimed_hash=sha(b"x"), artifact_root=self.root, snapshot=SNAP, locked_evals=self.locked, runner_invocations={"inv-verifier"})
                self.assertEqual(got, [f"malformed:{name.split('#')[0]}"])

    def test_a_manifest_that_is_not_an_object_or_holds_a_float_is_malformed(self) -> None:
        for bad in ("text", None, [1], {**self.manifest, "round": 1.0}):
            with self.subTest(bad):
                got = verify_manifest(bad, claimed_hash=sha(b"x"), artifact_root=self.root, snapshot=SNAP, locked_evals=self.locked, runner_invocations=set())  # type: ignore[arg-type]
                self.assertTrue(got and all(g.startswith("malformed:") for g in got))

    def test_a_claimed_hash_that_is_not_a_sha256_is_a_mismatch(self) -> None:
        self.assertEqual(self.verify(claimed_hash="nope", recompute=False), ["manifest-hash-mismatch"])

    def test_a_file_that_cannot_be_read_is_unsafe_not_an_exception(self) -> None:
        with mock_patch("hivesos.evidence.open", side_effect=PermissionError, create=True):
            self.assertEqual(self.verify(), ["artifact-unsafe:out/ev-1.log", "artifact-unsafe:out/ev-2.log"])

    def test_a_path_that_cannot_be_examined_is_unsafe_and_a_missing_one_is_missing(self) -> None:
        with mock_patch("hivesos.evidence.os.lstat", side_effect=PermissionError):
            self.assertEqual(self.verify(), ["artifact-unsafe:out/ev-1.log", "artifact-unsafe:out/ev-2.log"])
        with mock_patch("hivesos.evidence.os.lstat", side_effect=FileNotFoundError):
            self.assertEqual(self.verify(), ["artifact-missing:out/ev-1.log", "artifact-missing:out/ev-2.log"])

    def test_a_windows_reparse_point_is_a_link(self) -> None:
        real = os.lstat

        def fake(path):  # type: ignore[no-untyped-def]
            if Path(path).name == "out":
                return types.SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0x400)  # what a junction reports
            return real(path)

        with mock_patch("hivesos.evidence.os.lstat", fake):
            self.assertEqual(self.verify(), ["artifact-unsafe:out/ev-1.log", "artifact-unsafe:out/ev-2.log"])

    def test_every_top_level_field_is_part_of_the_hash(self) -> None:
        base = manifest_hash(self.manifest)
        for field, value in (("root_id", "root-2"), ("round", 2), ("snapshot_sha256", OTHER), ("environment_fingerprint", "windows"), ("manifest_version", 2)):
            with self.subTest(field):
                self.assertNotEqual(manifest_hash({**self.manifest, field: value}), base)

    def test_an_artifact_that_cannot_be_read_is_reported_as_missing_or_unsafe_not_raised(self) -> None:
        (self.root / "out" / "ev-1.log").unlink()
        (self.root / "out" / "ev-1.log").mkdir()  # a directory where a file should be
        self.assertEqual(self.verify(), ["artifact-missing:out/ev-1.log"])


if __name__ == "__main__":
    unittest.main()
