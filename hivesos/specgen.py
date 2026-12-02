# SPDX-License-Identifier: AGPL-3.0-or-later
"""Derive registry/roles.json, policies/timeouts.json and docs/roles.md from HIVESOS.md, the canonical source.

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


def main(argv: list[str] | None = None) -> int:
    check = "--check" in (sys.argv[1:] if argv is None else argv)
    spec = SPEC_PATH.read_text(encoding="utf-8")
    as_json = lambda doc: json.dumps(doc, indent=2, ensure_ascii=False) + "\n"  # noqa: E731
    outputs = {
        ROOT / "registry" / "roles.json": as_json(build_roles_doc(spec)),
        ROOT / "policies" / "timeouts.json": as_json(build_timeouts_doc(spec)),
        ROOT / "docs" / "roles.md": build_roles_md(spec),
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
