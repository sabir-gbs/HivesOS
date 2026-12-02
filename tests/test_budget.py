# SPDX-License-Identifier: AGPL-3.0-or-later
"""Timeout budget semantics from HIVESOS.md section 6. All arithmetic is exact (Fraction)."""
import json
import unittest
from fractions import Fraction
from pathlib import Path

from hivesos import specgen
from hivesos.budget import LaunchBlocked, effective_budget
from hivesos.registry import load_roles

ROOT = Path(__file__).resolve().parent.parent
SPEC = (ROOT / "HIVESOS.md").read_text(encoding="utf-8")
BIG = Fraction(100000)


def sh(role: str, remaining: Fraction = BIG, other: Fraction | None = None) -> tuple[Fraction, Fraction, Fraction]:
    b = effective_budget(role, remaining, other)
    return b.soft, b.idle, b.hard


class BudgetTests(unittest.TestCase):
    def test_spec_worked_example_terra_with_70_minutes_left(self) -> None:
        self.assertEqual(sh("computer-use-worker", Fraction(70))[0::2], (60, 70))

    def test_explicit_overrides_are_not_multiplied_again(self) -> None:
        self.assertEqual(sh("opus-auditor")[0::2], (30, 90))
        self.assertEqual(sh("sol-auditor")[0::2], (45, 180))
        self.assertEqual(sh("astra-judge")[0::2], (60, 240))
        self.assertEqual(sh("technical-escalation-judge")[0::2], (90, 360))
        self.assertEqual(sh("fable-judge")[0::2], (30, 120))
        self.assertEqual(sh("strategic-escalation-judge")[0::2], (45, 180))

    def test_auditor_without_override_gets_1_5_multiplier(self) -> None:
        # security-auditor is Astra XHIGH: base 60/180
        self.assertEqual(sh("security-auditor")[0::2], (90, 270))

    def test_routine_role_uses_base_profile(self) -> None:
        self.assertEqual(sh("general-worker")[0::2], (10, 30))  # Sonnet HIGH

    def test_complex_engineering_gets_1_25_multiplier(self) -> None:
        self.assertEqual(sh("complex-worker")[0::2], (25, 75))  # Sonnet XHIGH 20/60

    def test_numerical_roles_budgets(self) -> None:
        self.assertEqual(sh("numerical-analyst")[0::2], (45, 120))  # Sol XHIGH, routine
        self.assertEqual(sh("numerical-verifier")[0::2], (25, 75))  # Sonnet XHIGH 20/60 x 1.25, evaluator

    def test_idle_inspection_is_never_multiplied(self) -> None:
        self.assertEqual(sh("security-auditor")[1], 45)
        self.assertEqual(sh("complex-worker")[1], 15)

    def test_other_authorized_limit_can_be_tighter(self) -> None:
        self.assertEqual(sh("sol-auditor", BIG, Fraction(20))[0::2], (20, 20))

    def test_soft_never_exceeds_hard(self) -> None:
        for r in load_roles():
            soft, _, hard = sh(r.id, Fraction(17))
            self.assertLessEqual(soft, hard, r.id)

    def test_zero_or_negative_remaining_blocks_launch(self) -> None:
        for rem in (Fraction(0), Fraction(-5)):
            with self.assertRaises(LaunchBlocked):
                effective_budget("general-worker", rem)

    def test_zero_other_limit_blocks_launch(self) -> None:
        with self.assertRaises(LaunchBlocked):
            effective_budget("general-worker", BIG, Fraction(0))

    def test_unknown_role_rejected(self) -> None:
        with self.assertRaises(KeyError):
            effective_budget("no-such-role", BIG)

    def test_every_registry_role_resolves_to_a_budget(self) -> None:
        for r in load_roles():
            self.assertGreater(sh(r.id)[2], 0, r.id)

    def test_spec_f01_computed_values_that_the_worked_examples_annotate_wrongly(self) -> None:
        # Sol XHIGH hard 120 x 1.5 = 180 (not 270). Astra XHIGH hard 180 x 1.5 = 270, x 2.0 = 360.
        p = json.loads((ROOT / "policies" / "timeouts.json").read_text(encoding="utf-8"))
        self.assertEqual(Fraction(p["profiles"]["Sol XHIGH"]["hard"]) * Fraction(p["multipliers"]["auditor_judge"]), 180)
        self.assertEqual(Fraction(p["profiles"]["Astra XHIGH"]["hard"]) * Fraction(p["multipliers"]["auditor_judge"]), 270)
        self.assertEqual(Fraction(p["profiles"]["Astra XHIGH"]["hard"]) * Fraction(p["multipliers"]["escalation"]), 360)


class PolicyFileTests(unittest.TestCase):
    def test_every_role_has_exactly_one_class(self) -> None:
        p = json.loads((ROOT / "policies" / "timeouts.json").read_text(encoding="utf-8"))
        self.assertEqual(set(p["role_class"]), {r.id for r in load_roles()})
        self.assertTrue(set(p["role_class"].values()) <= set(p["multipliers"]))

    def test_generated_file_matches_spec(self) -> None:
        on_disk = json.loads((ROOT / "policies" / "timeouts.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk, specgen.build_timeouts_doc(SPEC))

    def test_missing_multiplier_sentence_is_detected(self) -> None:
        with self.assertRaises(ValueError):
            specgen.parse_multipliers(SPEC.replace("Default role multipliers on soft/hard only:", "Multipliers:"))

    def test_changed_multiplier_flows_through_to_the_policy(self) -> None:
        m = specgen.parse_multipliers(SPEC.replace("auditor/judge 1.5", "auditor/judge 1.6"))
        self.assertEqual(m["auditor_judge"], "1.6")

    def test_missing_override_sentence_is_detected(self) -> None:
        with self.assertRaises(ValueError):
            specgen.parse_overrides(SPEC.replace("Explicit role overrides take precedence:", "Overrides:"))


if __name__ == "__main__":
    unittest.main()
