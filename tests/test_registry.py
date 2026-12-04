# SPDX-License-Identifier: AGPL-3.0-or-later
"""Registry invariants from HIVESOS.md sections 1, 2 and 9, plus a drift guard against the spec."""
import json
import re
import unittest
from pathlib import Path

from hivesos import specgen
from hivesos.registry import load_roles

ROOT = Path(__file__).resolve().parent.parent
SPEC = (ROOT / "HIVESOS.md").read_text(encoding="utf-8")
KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
CLAUDE_FAMILIES = {"Sonnet", "Opus", "Fable"}
CODEX_FAMILIES = {"Sol", "Astra", "Terra"}


class RegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.roles = load_roles(ROOT / "registry" / "roles.json")
        self.by_id = {r.id: r for r in self.roles}

    def test_68_unique_roles(self) -> None:
        self.assertEqual(len(self.roles), 68)
        self.assertEqual(len(self.by_id), 68)

    def test_ids_are_stable_kebab_without_effort_or_version_suffix(self) -> None:
        for r in self.roles:
            self.assertRegex(r.id, KEBAB)
            self.assertIsNone(re.search(r"-(low|medium|high|xhigh|max)$", r.id), r.id)
            self.assertIsNone(re.search(r"\d+\.\d+", r.id), r.id)

    def test_provider_family_mapping(self) -> None:
        for r in self.roles:
            allowed = CLAUDE_FAMILIES if r.provider == "Claude Code" else CODEX_FAMILIES
            self.assertIn(r.family, allowed, r.id)
            self.assertIn(r.provider, {"Claude Code", "Codex"}, r.id)

    def test_terra_is_only_the_computer_use_worker_at_max(self) -> None:
        terra = [r for r in self.roles if r.family == "Terra"]
        self.assertEqual([r.id for r in terra], ["computer-use-worker"])
        self.assertEqual(terra[0].effort, "MAX")

    def test_content_writing_roles_are_claude_only_except_the_sol_verifier(self) -> None:
        prefixes = ("content-", "creative-", "copywriter", "brand-voice")
        for r in self.roles:
            if r.id.startswith(prefixes) and r.id != "content-eval-verifier":
                self.assertEqual(r.provider, "Claude Code", r.id)

    def test_main_orchestrator_is_sonnet_xhigh_on_claude_code(self) -> None:
        r = self.by_id["main-orchestrator"]
        self.assertEqual((r.provider, r.family, r.effort), ("Claude Code", "Sonnet", "XHIGH"))

    def test_mandatory_auditors_come_from_different_providers(self) -> None:
        o, s = self.by_id["opus-auditor"], self.by_id["sol-auditor"]
        self.assertEqual((o.provider, o.family), ("Claude Code", "Opus"))
        self.assertEqual((s.provider, s.family), ("Codex", "Sol"))

    def test_numerical_roles_exist_on_independent_providers(self) -> None:
        a, v = self.by_id["numerical-analyst"], self.by_id["numerical-verifier"]
        self.assertEqual((a.provider, a.family, a.effort), ("Codex", "Sol", "XHIGH"))
        self.assertEqual((v.provider, v.family, v.effort), ("Claude Code", "Sonnet", "XHIGH"))
        self.assertNotEqual(a.provider, v.provider)

    def test_no_terra_auditor_or_judge(self) -> None:
        for r in self.roles:
            if r.id.endswith(("-auditor", "-judge")):
                self.assertNotEqual(r.family, "Terra", r.id)

    def test_generated_file_matches_spec(self) -> None:
        on_disk = json.loads((ROOT / "registry" / "roles.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, specgen.build_roles_doc(SPEC))


class SpecParserNegativeTests(unittest.TestCase):
    def test_missing_markers_rejected(self) -> None:
        with self.assertRaises(ValueError):
            specgen.parse_registry("no registry here")

    def test_duplicate_role_rejected(self) -> None:
        dup = SPEC.replace("| `swarm-lead` |", "| `main-orchestrator` |", 1)
        with self.assertRaises(ValueError):
            specgen.parse_registry(dup)

    def test_malformed_row_rejected(self) -> None:
        bad = SPEC.replace("| `swarm-lead` | Claude Code | Sonnet | XHIGH |", "| `swarm-lead` | Claude Code |", 1)
        with self.assertRaises(ValueError):
            specgen.parse_registry(bad)


class RolesDocTests(unittest.TestCase):
    def test_generated_markdown_matches_spec_and_lists_every_role(self) -> None:
        md = (ROOT / "docs" / "roles.md").read_text(encoding="utf-8")
        self.assertEqual(md, specgen.build_roles_md(SPEC))
        for r in load_roles():
            self.assertIn(f"`{r.id}`", md)
        self.assertIn("68 roles", md)

    def test_markdown_has_no_dash_punctuation_the_house_style_forbids(self) -> None:
        md = specgen.build_roles_md(SPEC)
        self.assertNotIn("\u2014", md)
        self.assertNotIn("\u2013", md)


class SpecTraceabilityTests(unittest.TestCase):
    TRACE = SPEC.split("## 14. Requirement traceability")[1].split("## Appendix A")[0]

    def test_every_runtime_eval_is_traced_and_every_trace_resolves(self) -> None:
        defined = set(re.findall(r"^\| (RT-\d\d) \|", SPEC, re.M))
        self.assertEqual(defined, set(re.findall(r"RT-\d\d", self.TRACE)))
        self.assertEqual(len(defined), 27)

    def test_numerical_requirement_maps_to_rt21(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-11"))
        self.assertIn("RT-21", row)

    def test_grounding_requirement_maps_to_rt22(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-12"))
        self.assertIn("RT-22", row)

    def test_api_documentation_requirement_maps_to_rt23(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-13"))
        self.assertIn("RT-23", row)

    def test_security_requirement_maps_to_rt24(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-14"))
        self.assertIn("RT-24", row)

    def test_scan_requirement_maps_to_rt25(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-15"))
        self.assertIn("RT-25", row)

    def test_cli_only_requirement_maps_to_rt27(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-17"))
        self.assertIn("RT-27", row)

    def test_spec_forbids_api_keys_for_every_agent_and_removes_the_api_catalog_option(self) -> None:
        sec = SPEC.split("### 4.2 Provider CLIs only")[1].split("## 5. ")[0]
        for needle in ("every agent at every depth", "No agent, adapter, script or test uses an API key", "Child environments are built, not inherited",
                       "Preflight blocks", "`BLOCKED`", "No fallback", "Unknown means blocked", "never its value", "provider SDK"):
            self.assertIn(needle, sec)
        normative = SPEC.split("## Appendix A")[0]  # the amendment record and the old audit quote the replaced text
        self.assertNotIn("Default to existing authenticated subscriptions", normative)
        self.assertIn("never through an API key", normative)
        self.assertNotIn("Models API catalog is optional metadata", normative)

    def test_platform_requirement_maps_to_rt26(self) -> None:
        row = next(ln for ln in self.TRACE.splitlines() if ln.startswith("| REQ-16"))
        self.assertIn("RT-26", row)

    def test_spec_requires_support_for_macos_linux_and_windows(self) -> None:
        sec = SPEC.split("### 4.1 Platform support")[1].split("## 5. ")[0]
        for needle in ("macOS, Linux and Windows", "`BLOCKED`", "Launch without a shell", "confirmed termination",
                       "LF", "case rules", "not by calling platform tools", "platforms on which"):
            self.assertIn(needle, sec)
        self.assertIn("the platforms on which the mandatory evals passed", SPEC)

    def test_spec_makes_security_review_mandatory_for_sensitive_changes(self) -> None:
        sec = SPEC.split("### 7.5 Security review")[1].split("### 7.6 ")[0]
        for needle in ("`security-auditor`", "in addition to `opus-auditor` and `sol-auditor`", "policies/security-triggers.json",
                       "Fail closed", "opposite", "BLOCKED"):
            self.assertIn(needle, sec)

    def test_spec_requires_a_scan_record_before_any_change(self) -> None:
        sec = SPEC.split("### 7.6 Scan before change")[1].split("## 8. ")[0]
        for needle in ("Scan record", "reach list", "smallest complete change", "needs-evidence", "SHA-256"):
            self.assertIn(needle, sec)
        self.assertIn("| Scan record |", SPEC)
        self.assertIn("scan record ID", SPEC)
        self.assertIn("scan-record", SPEC)

    def test_spec_forbids_guessing_and_demands_grounding(self) -> None:
        sec = SPEC.split("### 7.3 Grounding")[1].split("### 7.4 ")[0]
        for needle in ("No agent guesses", "grounded in a recorded source", "`unknown`", "`hypothesis`", "mandatory failure"):
            self.assertIn(needle, sec)

    def test_spec_requires_live_official_documentation_before_api_calls(self) -> None:
        sec = SPEC.split("### 7.4 External API calls")[1].split("### 7.5 ")[0]
        for needle in ("latest official documentation", "read live in the current task", "Fail closed", "ApiReference"):
            self.assertIn(needle, sec)


if __name__ == "__main__":
    unittest.main()
