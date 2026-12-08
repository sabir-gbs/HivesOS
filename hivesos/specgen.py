# SPDX-License-Identifier: AGPL-3.0-or-later
"""Derive registry/roles.json, policies/timeouts.json, docs/roles.md and schemas/*.schema.json from HIVESOS.md, the canonical source.

Usage: python3 -m hivesos.specgen          write the generated files
       python3 -m hivesos.specgen --check  exit 1 if any generated file differs from the spec
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "HIVESOS.md"

# Spec section 6 names these roles in its override sentence. Prose name -> stable role id.
OVERRIDE_ROLES = {
    "Opus auditor": "opus-auditor",
    "Sol auditor": "sol-auditor",
    "Astra judge": "astra-judge",
    "Astra escalation judge": "technical-escalation-judge",
    "Fable judge": "fable-judge",
    "Fable escalation judge": "strategic-escalation-judge",
    "Terra worker": "computer-use-worker",
}
ESCALATION = {"technical-escalation-judge", "strategic-escalation-judge"}
# Interpretation (plan finding F-02): the spec names "complex engineering/evaluator" but maps no roles.
COMPLEX_EVALUATOR_EXTRA = {
    "debugging-worker", "eval-executor", "eval-verifier", "content-eval-verifier", "numerical-verifier",
}


def parse_registry(spec: str) -> list[dict[str, str]]:
    m = re.search(r"<!-- registry-start -->(.*?)<!-- registry-end -->", spec, re.S)
    if not m:
        raise ValueError("registry markers not found")
    rows = [ln for ln in m.group(1).strip().splitlines() if ln.startswith("|")][2:]
    roles: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if len(cells) != 5:
            raise ValueError(f"bad registry row: {row!r}")
        rid = cells[0].strip("`")
        if rid in seen:
            raise ValueError(f"duplicate role id: {rid}")
        seen.add(rid)
        roles.append({"id": rid, "provider": cells[1], "family": cells[2], "effort": cells[3], "scope": cells[4]})
    if not roles:
        raise ValueError("registry is empty")
    return roles


def parse_profiles(spec: str) -> dict[str, dict[str, int]]:
    parts = spec.split("| Model / effort | Soft | Idle inspection | Initial hard |", 1)
    if len(parts) != 2:
        raise ValueError("timeout table not found")
    profiles: dict[str, dict[str, int]] = {}
    for ln in parts[1].split("\n\n", 1)[0].splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if len(cells) == 4 and cells[1].isdigit():
            profiles[cells[0]] = {"soft": int(cells[1]), "idle": int(cells[2]), "hard": int(cells[3])}
    if not profiles:
        raise ValueError("timeout table is empty")
    return profiles


def parse_multipliers(spec: str) -> dict[str, str]:
    m = re.search(
        r"Default role multipliers on soft/hard only: routine (\d+\.\d+), complex engineering/evaluator (\d+\.\d+), "
        r"auditor/judge (\d+\.\d+), escalation judge (\d+\.\d+)",
        spec,
    )
    if not m:
        raise ValueError("role multiplier sentence not found")
    return dict(zip(("routine", "complex_evaluator", "auditor_judge", "escalation"), m.groups()))


def parse_overrides(spec: str) -> dict[str, dict[str, int]]:
    m = re.search(r"Explicit role overrides take precedence: (.*?) \(soft/hard\)", spec)
    if not m:
        raise ValueError("override sentence not found")
    found = {n.strip(): {"soft": int(s), "hard": int(h)} for n, s, h in re.findall(r"([A-Za-z ]+?) (\d+)/(\d+)", m.group(1))}
    if set(found) != set(OVERRIDE_ROLES):
        raise ValueError(f"override names changed: {sorted(found)}")
    return {OVERRIDE_ROLES[n]: v for n, v in found.items()}


def role_class(role_id: str) -> str:
    if role_id in ESCALATION:
        return "escalation"
    if role_id.endswith(("-auditor", "-judge")):
        return "auditor_judge"
    if "complex" in role_id or role_id in COMPLEX_EVALUATOR_EXTRA:
        return "complex_evaluator"
    return "routine"


def _header(spec: str) -> dict[str, str]:
    v = re.search(r"\*\*Version:\*\* (\d+\.\d+\.\d+)", spec)
    if not v:
        raise ValueError("spec version not found")
    return {"spec_version": v.group(1), "source_sha256": hashlib.sha256(spec.encode("utf-8")).hexdigest()}


def build_roles_doc(spec: str) -> dict[str, Any]:
    return {**_header(spec), "roles": parse_registry(spec)}


def build_timeouts_doc(spec: str) -> dict[str, Any]:
    ids = [r["id"] for r in parse_registry(spec)]
    overrides = parse_overrides(spec)
    unknown = set(overrides) - set(ids)
    if unknown:
        raise ValueError(f"override for role not in registry: {sorted(unknown)}")
    return {
        **_header(spec),
        "profiles": parse_profiles(spec),
        "multipliers": parse_multipliers(spec),
        "overrides": overrides,
        "role_class": {rid: role_class(rid) for rid in ids},
    }


def build_roles_md(spec: str) -> str:
    version = _header(spec)["spec_version"]
    roles = parse_registry(spec)
    out = [
        "<!-- Generated by `python3 -m hivesos.specgen` from HIVESOS.md. Do not edit by hand. -->",
        "",
        "# Role catalog",
        "",
        f"{len(roles)} roles from specification v{version}. This is a catalog, not a deployment: instantiate only the roles a task needs.",
        "",
        "| Provider | Family | Roles |",
        "|---|---|---:|",
    ]
    counts = Counter((r["provider"], r["family"]) for r in roles)
    providers = list(dict.fromkeys(r["provider"] for r in roles))
    out += [f"| {prov} | {fam} | {n} |" for prov in providers for (p2, fam), n in counts.items() if p2 == prov]
    for prov in providers:
        out += ["", f"## {prov}", "", "| Role | Model family | Effort | Scope |", "|---|---|---|---|"]
        out += [f"| `{r['id']}` | {r['family']} | {r['effort']} | {r['scope']} |" for r in roles if r["provider"] == prov]
    out += ["", "Model families and efforts are initial policies resolved at startup, not fixed version IDs (spec section 2).", ""]
    return "\n".join(out)


SHA256_PATTERN = "^[0-9a-f]{64}$"
TIMESTAMP_PATTERN = "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"
ID_PATTERN = "^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$"
# Spec section 7 record name -> schema file stem (the stems are the layout list in section 11).
RECORD_FILES = {
    "Task": "task", "Invocation": "invocation", "Finding": "finding", "Eval": "eval", "Work package": "work-package",
    "Evidence": "evidence", "Judge verdict": "verdict", "Claim (content)": "claim", "Calculation": "calculation",
    "API reference": "api-reference", "Scan record": "scan-record",
}
RECORDS_HEADER = "| Record | Required fields beyond shared metadata |"
SHARED_SENTENCE = ("with immutable IDs, root/round ID, snapshot hash, timestamps, producer invocation, "
                   "actual model/effort, and references")
SCHEMA_URL = "https://json-schema.org/draft/2020-12/schema"


def as_json(doc: Any) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def split_phrases(cell: str) -> list[str]:
    """Split on commas outside parentheses and backticks."""
    out, cur, depth, tick = [], "", 0, False
    for ch in cell:
        if ch == "`":
            tick = not tick
        elif not tick and ch == "(":
            depth += 1
        elif not tick and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not tick:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return [p for p in out + [cur.strip()] if p]


def parse_records(spec: str) -> dict[str, list[str]]:
    lines = spec.splitlines()
    if RECORDS_HEADER not in lines:
        raise ValueError("record table not found")
    rows: dict[str, list[str]] = {}
    for ln in lines[lines.index(RECORDS_HEADER) + 2:]:
        if not ln.startswith("|"):
            break
        cells = [c.strip() for c in ln.strip()[1:-1].split("|")]
        if len(cells) != 2 or cells[0] not in RECORD_FILES or cells[0] in rows:
            raise ValueError(f"unexpected or duplicate record row: {ln[:60]!r}")
        rows[cells[0]] = split_phrases(cells[1])
    if set(rows) != set(RECORD_FILES):
        raise ValueError(f"record table is missing {sorted(set(RECORD_FILES) - set(rows))}")
    return rows


def field_key(phrase: str) -> str:
    p = re.sub(r"\([^)]*\)", "", phrase).lower().replace("where applicable", "")
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"^\s*the\s+", "", p)).strip("_")


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"common.schema.json#/$defs/{name}"}


def _obj(**props: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


# Fields whose type the spec makes explicit. Every other field is a non-empty string: the schema is a floor,
# and a later amendment tightens a field by naming its type.
OVERRIDES: dict[tuple[str, str], dict[str, Any]] = {
    ("invocation", "provider_model_effort"): _obj(provider=_ref("text"), model=_ref("text"), effort=_ref("text")),
    ("invocation", "start_end"): _obj(start=_ref("timestamp"), end={"type": ["string", "null"], "pattern": TIMESTAMP_PATTERN}),
    ("eval", "mandatory_flag"): {"type": "boolean"},
    ("evidence", "exit_code"): {"type": ["integer", "null"]},
    ("verdict", "score_per_criterion"): {"type": "array", "minItems": 1, "items": {"type": "integer", "minimum": 0, "maximum": 10}},
    ("scan-record", "files_read"): {"type": "array", "items": _obj(path=_ref("text"), sha256=_ref("sha256"))},
    ("scan-record", "searches_run"): {"type": "array", "items": _obj(
        pattern=_ref("text"), scope=_ref("text"), result_count={"type": "integer", "minimum": 0}, result_sha256=_ref("sha256"))},
    ("scan-record", "reach_list"): {"type": "array", "items": _obj(path=_ref("text"), reason=_ref("text"))},
    ("scan-record", "amendments"): {"type": "array", "items": _obj(reason=_ref("text"), timestamp=_ref("timestamp"))},
}
HASH_KEYS = {"approval_lock_hash", "raw_output_screenshot_source_hash", "content_sha_256", "raw_output_hash"}
TIMESTAMP_KEYS = {"timestamp", "retrieval_timestamp"}
TEXT_ARRAY_KEYS = {"dependencies", "provider_restrictions", "files_sections", "regression_requirements",
                   "evidence_requirements", "safety_constraints"}


def _enum_from(phrase: str) -> list[str] | None:
    m = re.search(r"\(([^)]*)\)", phrase)
    if not m:
        return None
    ticks = re.findall(r"`([^`]+)`", m.group(1))
    if ticks:
        return ticks
    return m.group(1).split("/") if "/" in m.group(1) and " " not in m.group(1) else None


def _field_schema(stem: str, phrase: str, key: str, spec: str) -> dict[str, Any]:
    if (stem, key) in OVERRIDES:
        return OVERRIDES[(stem, key)]
    if (stem, key) == ("verdict", "decision"):
        m = re.search(r"Judge verdict enum: ([^.]+)\.", spec)
        if not m:
            raise ValueError("judge verdict enum not found")
        return {"enum": re.findall(r"`([a-z-]+)`", m.group(1))}
    enum = _enum_from(phrase)
    if enum:
        return {"enum": enum}
    if key in HASH_KEYS:
        return _ref("sha256")
    if key in TIMESTAMP_KEYS:
        return _ref("timestamp")
    if key.endswith("_hashes"):
        return {"type": "array", "items": _ref("sha256")}
    if key.endswith("_refs") or (key.endswith("_ids") and not key.endswith("urls_ids")):
        return {"type": "array", "items": _ref("id")}
    if key.endswith(("_references", "_versions")) or key in TEXT_ARRAY_KEYS:
        return {"type": "array", "items": _ref("text")}
    if key.endswith("_id"):
        return _ref("id")
    return _ref("text")


def build_schemas(spec: str) -> dict[str, dict[str, Any]]:
    """One schema per section 7 record, plus common.schema.json. Keys are file names."""
    if SHARED_SENTENCE not in spec:
        raise ValueError("the shared-metadata sentence in section 7 changed: review the common fields")
    common = {"$schema": SCHEMA_URL, "title": "HivesOS shared definitions", "$defs": {
        "schema_version": {"type": "integer", "const": 1},
        "sha256": {"type": "string", "pattern": SHA256_PATTERN},
        "timestamp": {"type": "string", "pattern": TIMESTAMP_PATTERN},
        "id": {"type": "string", "pattern": ID_PATTERN},
        "text": {"type": "string", "minLength": 1},
    }}
    meta = {
        "schema_version": _ref("schema_version"), "record_type": None, "root_id": _ref("id"),
        "round": {"type": ["integer", "null"], "minimum": 1, "maximum": 3},
        "snapshot_sha256": _ref("sha256"), "created_at": _ref("timestamp"),
        "producer_invocation": {"type": ["string", "null"], "pattern": ID_PATTERN},
        "actual_model": {"type": ["string", "null"], "minLength": 1},
        "actual_effort": {"type": ["string", "null"], "minLength": 1},
        "references": {"type": "array", "items": _ref("text")},
    }
    out: dict[str, dict[str, Any]] = {"common.schema.json": common}
    for record, phrases in parse_records(spec).items():
        stem = RECORD_FILES[record]
        props = {**meta, "record_type": {"const": stem}}
        required = list(props)
        for ph in phrases:
            key = field_key(ph)
            if key in props:
                raise ValueError(f"{record}: field {key!r} repeats a shared or earlier field")
            props[key] = _field_schema(stem, ph, key, spec)
            if "where applicable" not in ph:
                required.append(key)
        out[f"{stem}.schema.json"] = {
            "$schema": SCHEMA_URL, "title": f"HivesOS {record} record", "x-spec-record": record, "x-spec-fields": phrases,
            "type": "object", "additionalProperties": False, "required": required, "properties": props,
        }
    return out


def main(argv: list[str] | None = None) -> int:
    check = "--check" in (sys.argv[1:] if argv is None else argv)
    spec = SPEC_PATH.read_text(encoding="utf-8")
    outputs = {
        ROOT / "registry" / "roles.json": as_json(build_roles_doc(spec)),
        ROOT / "policies" / "timeouts.json": as_json(build_timeouts_doc(spec)),
        ROOT / "docs" / "roles.md": build_roles_md(spec),
        **{ROOT / "schemas" / name: as_json(doc) for name, doc in build_schemas(spec).items()},
    }
    drift = False
    for path, text in outputs.items():
        rel = path.relative_to(ROOT)
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                print(f"drift: {rel}")
                drift = True
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            print(f"wrote {rel}")
    return 1 if drift else 0


if __name__ == "__main__":
    raise SystemExit(main())
