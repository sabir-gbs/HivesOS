# SPDX-License-Identifier: AGPL-3.0-or-later
"""Valid section 7 record fixtures, checked against the generated schemas by the tests that use them."""
import hashlib
import json

SNAP = hashlib.sha256(b"candidate snapshot").hexdigest()
OTHER = hashlib.sha256(b"a newer revision").hexdigest()
ARGV = ["python3", "-m", "unittest", "tests.test_parser"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def eval_record(eval_id: str = "ev-1", **over):  # type: ignore[no-untyped-def]
    rec = {
        "schema_version": 1, "record_type": "eval", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:00:00Z",
        "producer_invocation": "inv-judge", "actual_model": "gpt-6.2-astra", "actual_effort": "high", "references": ["F-1"],
        "eval_id": eval_id, "finding_requirement_ids": ["F-1"], "objective": "the parser rejects an empty name",
        "test_kind": "deterministic command", "baseline": "fails on the base snapshot", "fixture_input_environment_versions": ["fixture v1"],
        "reproducible_steps_or_command": json.dumps(ARGV), "expected_result": "exit status 0, 12 tests", "threshold_tolerance": "none",
        "regression_requirements": ["the full suite passes"], "mandatory_flag": True, "evidence_requirements": ["raw output hash"],
        "safety_constraints": ["no network"], "approval_lock_hash": "0" * 64,
    }
    rec.update(over)
    return rec


def finding_record(finding_id: str = "F-1", **over):  # type: ignore[no-untyped-def]
    rec = {
        "schema_version": 1, "record_type": "finding", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:00:00Z",
        "producer_invocation": "inv-judge", "actual_model": "gpt-6.2-astra", "actual_effort": "high", "references": [],
        "finding_id": finding_id, "type": "defect", "severity": "high", "requirement_criterion_ids": ["REQ-1"], "evidence": "parser.py:12 accepts an empty name",
        "current_expected_behavior": "accepts an empty name; expected: refuse it", "baseline": "fails on the base snapshot", "root_cause_or_hypothesis": "a missing length check",
        "impact": "a bad record reaches the store", "proposed_remedy": "refuse an empty name", "files_sections": ["parser.py"], "dependencies": [],
        "eval_ids": ["ev-1"], "recommended_worker_role": "general-worker", "complexity": "small", "disposition": "approved",
    }
    rec.update(over)
    return rec


def evidence_record(evidence_id: str = "evd-1", **over):  # type: ignore[no-untyped-def]
    rec = {
        "schema_version": 1, "record_type": "evidence", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:30:00Z",
        "producer_invocation": "inv-worker", "actual_model": "claude-sonnet-5-5", "actual_effort": "high", "references": [],
        "evidence_id": evidence_id, "eval_id": "ev-1", "actual_snapshot": SNAP, "runner_invocation": "inv-worker", "command_steps": json.dumps(ARGV),
        "fixture_environment_fingerprint": "linux-x86_64 py3.13", "exit_code": 0, "observed_result": "12 tests, 0 failures", "raw_output_screenshot_source_hash": sha(b"output"),
        "verdict": "pass", "timestamp": "2026-12-04T12:30:00Z", "limitations": "none known",
    }
    rec.update(over)
    return rec
