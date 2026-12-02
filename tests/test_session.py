# SPDX-License-Identifier: AGPL-3.0-or-later
"""The session lock (HIVESOS.md section 3 item 6 and section 11): bound models, no silent change, atomic file."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hivesos.session import LockViolation, SessionLock

REQ = "a" * 64
T = "2026-12-02T10:00:00Z"


def lock():
    return SessionLock("root-1", REQ, clock=lambda: T)


class BindTests(unittest.TestCase):
    def test_a_role_is_bound_once_and_rebinding_the_same_value_is_a_no_op(self) -> None:
        s = lock()
        s.bind("main-orchestrator", "m-1", "xhigh")
        s.bind("main-orchestrator", "m-1", "XHIGH")
        self.assertEqual(s.binding("main-orchestrator"), ("m-1", "XHIGH"))

    def test_a_different_model_or_effort_mid_session_is_refused(self) -> None:
        s = lock()
        s.bind("main-orchestrator", "m-1", "XHIGH")
        for model, effort in (("m-2", "XHIGH"), ("m-1", "HIGH")):
            with self.assertRaisesRegex(LockViolation, "silent"):
                s.bind("main-orchestrator", model, effort)
        self.assertEqual(s.binding("main-orchestrator"), ("m-1", "XHIGH"))

    def test_only_registry_roles_can_be_bound(self) -> None:
        with self.assertRaises(LockViolation):
            lock().bind("not-a-role", "m", "HIGH")

    def test_an_unbound_role_has_no_binding(self) -> None:
        self.assertIsNone(lock().binding("main-orchestrator"))


class SubstitutionTests(unittest.TestCase):
    def test_a_substitution_needs_a_reason_and_evidence_and_leaves_verification_pending(self) -> None:
        s = lock()
        s.bind("main-orchestrator", "m-1", "XHIGH")
        for reason, evidence in (("", "ev"), ("why", ""), ("  ", "ev")):
            with self.assertRaises(LockViolation, msg=f"{reason!r} {evidence!r}"):
                s.substitute("main-orchestrator", "m-2", "XHIGH", reason=reason, evidence_ref=evidence)
        self.assertEqual(s.binding("main-orchestrator"), ("m-1", "XHIGH"))
        s.substitute("main-orchestrator", "m-2", "XHIGH", reason="m-1 retired", evidence_ref="ev-9")
        self.assertEqual(s.binding("main-orchestrator"), ("m-2", "XHIGH"))
        self.assertEqual(s.pending_verification(), ["main-orchestrator"])
        rec = s.substitutions[-1]
        self.assertEqual((rec["from"], rec["to"], rec["reason"], rec["at"]), (["m-1", "XHIGH"], ["m-2", "XHIGH"], "m-1 retired", T))

    def test_verification_is_cleared_only_with_a_judge_verdict_reference(self) -> None:
        s = lock()
        s.bind("main-orchestrator", "m-1", "XHIGH")
        s.substitute("main-orchestrator", "m-2", "XHIGH", reason="r", evidence_ref="e")
        with self.assertRaises(LockViolation):
            s.clear_verification("main-orchestrator", "")
        with self.assertRaises(LockViolation):
            s.clear_verification("sol-auditor", "verdict-1")  # nothing pending for that role
        s.clear_verification("main-orchestrator", "verdict-1")
        self.assertEqual(s.pending_verification(), [])

    def test_substituting_an_unbound_role_is_refused(self) -> None:
        with self.assertRaises(LockViolation):
            lock().substitute("main-orchestrator", "m", "HIGH", reason="r", evidence_ref="e")


class RequirementsTests(unittest.TestCase):
    def test_initial_requirements_are_immutable(self) -> None:
        s = lock()
        s.check_requirements(REQ)
        with self.assertRaisesRegex(LockViolation, "requirements"):
            s.check_requirements("b" * 64)

    def test_the_root_id_is_required(self) -> None:
        for bad in ("", "  "):
            with self.assertRaises(LockViolation):
                SessionLock(bad, REQ, clock=lambda: T)

    def test_the_requirements_hash_must_be_a_sha256(self) -> None:
        with self.assertRaises(LockViolation):
            SessionLock("root-1", "short", clock=lambda: T)


class FileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sessions" / "root-1" / "session.lock.json"

    def filled(self):
        s = lock()
        s.bind("main-orchestrator", "m-1", "XHIGH")
        s.bind("sol-auditor", "x-1", "HIGH")
        s.substitute("sol-auditor", "x-2", "HIGH", reason="r", evidence_ref="e")
        return s

    def test_save_and_load_round_trip_with_lf_and_utf8(self) -> None:
        s = self.filled()
        s.save(self.path)
        raw = self.path.read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertTrue(raw.endswith(b"\n"))
        back = SessionLock.load(self.path, clock=lambda: T)
        self.assertEqual(back.to_doc(), s.to_doc())
        self.assertEqual(back.pending_verification(), ["sol-auditor"])
        with self.assertRaises(LockViolation):
            back.bind("main-orchestrator", "m-9", "XHIGH")

    def test_a_failed_save_leaves_the_old_file_and_no_temporary_file(self) -> None:
        s = self.filled()
        s.save(self.path)
        before = self.path.read_bytes()
        s.clear_verification("sol-auditor", "v")
        with mock.patch("os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            s.save(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["session.lock.json"])

    def test_a_corrupt_or_foreign_file_is_refused(self) -> None:
        self.path.parent.mkdir(parents=True)
        for text in ("{not json", json.dumps({"schema_version": 2}), json.dumps([]), json.dumps({"schema_version": 1})):
            self.path.write_text(text, encoding="utf-8", newline="\n")
            with self.assertRaises(LockViolation, msg=text):
                SessionLock.load(self.path, clock=lambda: T)

    def test_a_complete_file_from_another_schema_version_is_refused(self) -> None:
        self.filled().save(self.path)
        doc = json.loads(self.path.read_text(encoding="utf-8"))
        doc["schema_version"] = 2
        self.path.write_text(json.dumps(doc), encoding="utf-8", newline="\n")
        with self.assertRaisesRegex(LockViolation, "schema_version"):
            SessionLock.load(self.path, clock=lambda: T)

    def test_a_missing_file_is_refused(self) -> None:
        with self.assertRaises(LockViolation):
            SessionLock.load(self.path, clock=lambda: T)


if __name__ == "__main__":
    unittest.main()
