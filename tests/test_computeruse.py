# SPDX-License-Identifier: AGPL-3.0-or-later
"""The computer-use gate: HIVESOS.md section 4.1 items 3 and 6, section 4 (Terra), runtime evals RT-16 and RT-26 (f)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hivesos.computeruse import ComputerUse, VerifiedAdapter, claim_surface, evidence_only, host_platform, surface_scope
from hivesos.store import Store
from tests.records import evidence_record, finding_record

TERRA = "computer-use-worker"
MAC = VerifiedAdapter("macos", "main", "ev-mac")
LINUX = VerifiedAdapter("linux", "main", "ev-linux")


class AdapterTests(unittest.TestCase):
    def test_a_verified_adapter_names_a_platform_a_surface_and_its_evidence(self) -> None:
        self.assertEqual((MAC.platform, MAC.surface, MAC.evidence_ref), ("macos", "main", "ev-mac"))

    def test_a_bad_platform_surface_or_evidence_is_refused(self) -> None:
        for args in (("beos", "main", "ev"), ("macos", "", "ev"), ("macos", "Main", "ev"), ("macos", "a b", "ev"), ("macos", "x" * 65, "ev"),
                     ("macos", "main", ""), ("macos", "main", "has space"), ("macos", "main", None), (None, "main", "ev"), ("macos", None, "ev")):
            with self.subTest(args), self.assertRaises(ValueError):
                VerifiedAdapter(*args)  # type: ignore[arg-type]

    def test_the_surface_scope_is_a_desktop_resource(self) -> None:
        self.assertEqual(surface_scope("main"), "desktop:main")
        for bad in ("", "Main", "a b", "x" * 65, None, 5):
            with self.subTest(bad), self.assertRaises(ValueError):
                surface_scope(bad)  # type: ignore[arg-type]

    def test_the_host_platform_is_one_of_the_three(self) -> None:
        self.assertIn(host_platform(), ("linux", "macos", "windows"))

    def test_each_system_maps_to_its_own_platform_and_an_unknown_one_stays_unknown(self) -> None:
        for system, want in (("darwin", "macos"), ("win32", "windows"), ("linux", "linux"), ("linux2", "linux"), ("freebsd14", "unknown"), ("sunos5", "unknown")):
            with self.subTest(system), mock.patch("hivesos.computeruse.sys.platform", system):
                self.assertEqual(host_platform(), want)


class BlockerTests(unittest.TestCase):
    def test_other_roles_are_never_held_by_the_gate(self) -> None:
        self.assertEqual(ComputerUse("macos", ()).blockers("general-worker", ()), [])
        self.assertEqual(ComputerUse("windows", ()).blockers("opus-auditor", ("desktop:main",)), [])

    def test_with_no_verified_adapter_on_the_platform_terra_is_blocked_there(self) -> None:
        got = ComputerUse("macos", ()).blockers(TERRA, ("desktop:main",))
        self.assertEqual(got, ["computer-use:no-verified-adapter:macos"])

    def test_an_adapter_verified_on_another_platform_does_not_count(self) -> None:
        self.assertEqual(ComputerUse("macos", (LINUX,)).blockers(TERRA, ("desktop:main",)), ["computer-use:no-verified-adapter:macos"])
        self.assertEqual(ComputerUse("linux", (LINUX,)).blockers(TERRA, ("desktop:main",)), [])

    def test_terra_needs_the_lock_of_a_verified_surface(self) -> None:
        gate = ComputerUse("macos", (MAC,))
        self.assertEqual(gate.blockers(TERRA, ()), ["computer-use:no-surface-lock"])
        self.assertEqual(gate.blockers(TERRA, ("desktop:other",)), ["computer-use:no-surface-lock"])  # a surface nobody verified
        self.assertEqual(gate.blockers(TERRA, ("provider:codex",)), ["computer-use:no-surface-lock"])
        self.assertEqual(gate.blockers(TERRA, ("desktop:main",)), [])
        self.assertEqual(gate.blockers(TERRA, ("provider:codex", "desktop:main")), [])

    def test_both_reasons_are_reported_in_order(self) -> None:
        self.assertEqual(ComputerUse("macos", ()).blockers(TERRA, ()), ["computer-use:no-verified-adapter:macos", "computer-use:no-surface-lock"])

    def test_a_resource_that_is_not_a_surface_is_no_lock_even_when_nothing_was_verified(self) -> None:
        self.assertEqual(ComputerUse("macos", ()).blockers(TERRA, ("provider:codex",)), ["computer-use:no-verified-adapter:macos", "computer-use:no-surface-lock"])

    def test_an_unknown_platform_blocks_terra(self) -> None:
        self.assertEqual(ComputerUse("haiku", ()).blockers(TERRA, ("desktop:main",)), ["computer-use:unknown-platform"])
        self.assertEqual(ComputerUse("haiku", ()).blockers("general-worker", ()), [])

    def test_the_gate_is_built_from_exact_types(self) -> None:
        for args in (("macos", [MAC]), ("macos", (MAC, "x")), (5, ()), ("macos", None)):
            with self.subTest(args), self.assertRaises(ValueError):
                ComputerUse(*args)  # type: ignore[arg-type]

    def test_a_bad_resource_list_is_not_a_pass(self) -> None:
        gate = ComputerUse("macos", (MAC,))
        for bad in ("desktop:main", None, 5):
            with self.subTest(bad):
                self.assertEqual(gate.blockers(TERRA, bad), ["computer-use:no-surface-lock"])  # type: ignore[arg-type]


class LockTests(unittest.TestCase):
    def test_claiming_a_surface_sets_a_limit_of_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "s.db")
            try:
                self.assertEqual(claim_surface(store, "main"), ("desktop:main",))
                self.assertEqual(dict(store._conn.execute("SELECT scope, max_live FROM limits").fetchall())["desktop:main"], 1)
            finally:
                store.close()


class EvidenceOnlyTests(unittest.TestCase):
    terra = {"inv-terra"}

    def rows(self, *records):  # type: ignore[no-untyped-def]
        return evidence_only(list(records), self.terra)

    def test_terra_evidence_with_no_verdict_is_accepted(self) -> None:
        self.assertEqual(self.rows(evidence_record("evd-1", producer_invocation="inv-terra", verdict="unverified")), [])

    def test_terra_does_not_decide_a_verdict(self) -> None:
        for verdict in ("pass", "fail", "blocked"):
            with self.subTest(verdict):
                self.assertEqual(self.rows(evidence_record("evd-1", producer_invocation="inv-terra", verdict=verdict)), ["computer-use:verdict:evd-1"])

    def test_terra_produces_evidence_and_nothing_else(self) -> None:
        self.assertEqual(self.rows(finding_record("F-1", producer_invocation="inv-terra")), ["computer-use:record-not-evidence:finding"])

    def test_a_record_of_another_producer_is_not_judged_here(self) -> None:
        self.assertEqual(self.rows(evidence_record("evd-1", producer_invocation="inv-verifier", verdict="pass"), finding_record("F-1", producer_invocation="inv-judge")), [])

    def test_every_problem_is_reported_once_and_sorted(self) -> None:
        got = self.rows(evidence_record("evd-2", producer_invocation="inv-terra", verdict="pass"), evidence_record("evd-1", producer_invocation="inv-terra", verdict="fail"),
                        evidence_record("evd-1", producer_invocation="inv-terra", verdict="fail"))
        self.assertEqual(got, ["computer-use:verdict:evd-1", "computer-use:verdict:evd-2"])

    def test_a_producer_that_is_not_a_name_is_not_terra_and_never_crashes_the_check(self) -> None:
        self.assertEqual(self.rows(evidence_record("evd-1", producer_invocation=["inv-terra"], verdict="pass"), evidence_record("evd-2", producer_invocation=None, verdict="pass")), [])

    def test_a_name_that_is_not_a_plain_id_is_not_echoed(self) -> None:
        bad = "x y\nsecret-looking text"
        self.assertEqual(self.rows(evidence_record(bad, producer_invocation="inv-terra", verdict="pass")), ["computer-use:verdict:invalid"])
        self.assertEqual(self.rows({"record_type": bad, "producer_invocation": "inv-terra"}), ["computer-use:record-not-evidence:invalid"])
        self.assertEqual(self.rows({"producer_invocation": "inv-terra"}), ["computer-use:record-not-evidence:invalid"])

    def test_many_problems_come_out_in_sorted_order(self) -> None:
        records = [evidence_record(f"evd-{n}", producer_invocation="inv-terra", verdict="pass") for n in range(9, 0, -1)]
        self.assertEqual(self.rows(*records), [f"computer-use:verdict:evd-{n}" for n in range(1, 10)])

    def test_a_row_that_is_not_a_record_from_terra_is_refused(self) -> None:
        self.assertEqual(self.rows("text"), ["computer-use:malformed-record"])
        self.assertEqual(evidence_only("text", self.terra), ["computer-use:malformed-record"])  # type: ignore[arg-type]
        self.assertEqual(evidence_only([], "inv-terra"), ["computer-use:malformed-record"])  # type: ignore[arg-type]
        self.assertEqual(evidence_only(None, self.terra), ["computer-use:malformed-record"])  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
