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


def calculation_record(calculation_id: str = "calc-1", **over):  # type: ignore[no-untyped-def]
    """A Calculation record in the text conventions `hivesos/figures.py` reads: JSON in the free-text fields, `name=value` lines in the output."""
    rec = {
        "schema_version": 1, "record_type": "calculation", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:00:00Z",
        "producer_invocation": "inv-analyst", "actual_model": "gpt-6.2-astra", "actual_effort": "high", "references": ["F-1"],
        "calculation_id": calculation_id, "finding_eval_claim_refs": ["F-1"],
        "input_sources_with_paths_or_urls": json.dumps(["data/sales.csv"]),
        "retrieval_dates_and_sha_256_digests": json.dumps({"data/sales.csv": {"sha256": sha(b"a,1.10\nb,2.20\n"), "retrieved": "2026-12-04"}}),
        "script_path_and_sha_256": json.dumps({"path": "calc/total.py", "sha256": sha(b"print('total')\n")}),
        "interpreter_path_and_version": "python3 3.13.1", "library_versions": ["decimal 3.13.1"],
        "command": json.dumps(["python3", "-I", "calc/total.py"]), "exit_code": "0", "raw_output_hash": sha(b"total=3.30\ncount=2\n"),
        "assertions_run_and_results": json.dumps([{"assertion": "row count matches the source", "result": "pass"}, {"assertion": "no null in outputs", "result": "pass"}]),
        "cross_check_method_and_result": json.dumps({"method": "second script using integer cents", "result": "agree"}),
        "label": "verified", "limitations": "one source file, no currency conversion",
    }
    rec.update(over)
    return rec


def api_reference_record(reference_id: str = "ref-1", *, page: bytes = b"", **over):  # type: ignore[no-untyped-def]
    """An ApiReference record in the text conventions `hivesos/apiref.py` reads: JSON lists for the parameters and required fields, JSON for the call."""
    rec = {
        "schema_version": 1, "record_type": "api-reference", "root_id": "root-1", "round": 1, "snapshot_sha256": SNAP, "created_at": "2026-12-04T12:00:00Z",
        "producer_invocation": "inv-worker", "actual_model": "claude-sonnet-5-5", "actual_effort": "high", "references": [],
        "reference_id": reference_id, "call_id": "call-1", "provider": "example", "endpoint_or_method_or_flag": "POST /v1/items",
        "official_url": "https://docs.example.com/api/items", "retrieval_timestamp": "2026-12-04T12:05:00Z", "content_sha_256": sha(page),
        "documentation_or_api_version": "v1", "parameters": json.dumps(["name", "size"]), "required_fields": json.dumps(["name"]),
        "enums_and_constraints_read": "size is one of small, large", "call_as_planned_and_as_made": json.dumps({"planned": "POST /v1/items name=a size=small", "made": None}),
        "verdict": "matches", "limitations": "none known",
    }
    rec.update(over)
    return rec
