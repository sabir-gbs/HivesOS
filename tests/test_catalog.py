# SPDX-License-Identifier: AGPL-3.0-or-later
"""Catalog normalization, qualification and role selection (HIVESOS.md section 3, inputs to RT-01 to RT-03)."""
import unittest
from unittest import mock

from hivesos import catalog
from hivesos.catalog import CatalogError, QualCache, QualKey, QualResult, RoleBlocked
from hivesos.registry import Role

ORCH = Role("main-orchestrator", "Claude Code", "Sonnet", "XHIGH", "Plan, route, track and gate every root task")
META = dict(provider="Claude Code", auth_mode="subscription", observed_at="2026-12-02T00:00:00Z",
            metadata_source="fixture", evidence_ref="ev-1")
FP = dict(role_profile="orchestrator", fingerprint="fp-1", suite_version="s1")


def raw(model, released, **kw):
    base = dict(family="Sonnet", exact_model_id=model, release_or_version=model, released_at=released, lifecycle="active",
                supported_efforts=["high", "xhigh"], capabilities=["tools"], access_status="available")
    return {**base, **kw}


def entry(model, released, **kw):
    meta = {k: kw.pop(k) for k in list(kw) if k in META}
    return catalog.normalize(raw(model, released, **kw), **{**META, **meta})


def passing(model, effort="XHIGH", **kw):
    return QualResult(QualKey(model, effort, FP["role_profile"], FP["fingerprint"], FP["suite_version"]), 20, 20, "ev-q", **kw)


def cache(*results):
    c = QualCache()
    for r in results:
        c.put(r)
    return c


class NormalizeTests(unittest.TestCase):
    def test_every_spec_field_is_present_and_forms_are_normalized(self) -> None:
        e = entry("m-1", "2026-01-01", lifecycle="Active")
        self.assertEqual((e.provider, e.auth_mode, e.family, e.exact_model_id, e.release_or_version), ("Claude Code", "subscription", "Sonnet", "m-1", "m-1"))
        self.assertEqual((e.lifecycle, e.supported_efforts, e.capabilities), ("active", ("HIGH", "XHIGH"), ("tools",)))
        self.assertEqual((e.access_status, e.observed_at, e.metadata_source, e.evidence_ref), ("available", "2026-12-02T00:00:00Z", "fixture", "ev-1"))

    def test_access_and_lifecycle_are_case_insensitive(self) -> None:
        e = entry("m", "2026-01-01", access_status="Available", lifecycle="ACTIVE")
        self.assertTrue(catalog.available(e))

    def test_efforts_are_deduplicated_in_order(self) -> None:
        self.assertEqual(entry("m", "2026-01-01", supported_efforts=["xhigh", "XHIGH", "high"]).supported_efforts, ("XHIGH", "HIGH"))

    def test_missing_or_malformed_fields_are_rejected_by_name(self) -> None:
        for key in ("family", "exact_model_id", "lifecycle", "supported_efforts", "access_status"):
            r = raw("m", "2026-01-01")
            del r[key]
            with self.assertRaisesRegex(CatalogError, key):
                catalog.normalize(r, **META)
        for bad in (dict(exact_model_id=""), dict(released_at="last tuesday"), dict(supported_efforts="xhigh"), dict(supported_efforts=[])):
            with self.assertRaises(CatalogError, msg=str(bad)):
                catalog.normalize(raw("m", "2026-01-01", **bad), **META)

    def test_a_missing_release_time_is_allowed_but_unordered(self) -> None:
        e = catalog.normalize({k: v for k, v in raw("m", "x").items() if k != "released_at"}, **META)
        self.assertIsNone(e.released_at)


class CollectTests(unittest.TestCase):
    def test_follows_cursors_across_pages(self) -> None:
        pages = {None: ([1, 2], "a"), "a": ([], "b"), "b": ([3], None)}
        self.assertEqual(catalog.collect(lambda c: pages[c]), [1, 2, 3])

    def test_a_repeated_cursor_is_an_error_not_a_loop(self) -> None:
        with self.assertRaisesRegex(CatalogError, "repeated"):
            catalog.collect(lambda c: ([1], "same"))

    def test_the_page_limit_stops_a_runaway_catalog(self) -> None:
        n = iter(range(10**6))
        with mock.patch.object(catalog, "MAX_PAGES", 5), self.assertRaisesRegex(CatalogError, "limit"):
            catalog.collect(lambda c: ([1], str(next(n))))

    def test_a_failing_page_fails_the_whole_collection(self) -> None:
        def fetch(c):
            if c == "a":
                raise OSError("boom")
            return [1], "a"
        with self.assertRaises(OSError):
            catalog.collect(fetch)

    def test_an_empty_string_cursor_ends_the_list(self) -> None:
        self.assertEqual(catalog.collect(lambda c: ([1], "")), [1])


class StandingTests(unittest.TestCase):
    def stand(self, entries, qualified=lambda e: False, active=None, effort="XHIGH"):
        return catalog.standing(entries, provider="Claude Code", family="Sonnet", effort=effort, qualified=qualified, active=active)

    def test_latest_is_by_release_time_not_by_version_text(self) -> None:
        old, new = entry("m-9", "2026-01-01"), entry("m-10", "2026-06-01")
        self.assertGreater("m-9", "m-10")  # the lexicographic trap
        self.assertEqual(self.stand([old, new]).latest_discovered, new)
        self.assertEqual(self.stand([new, old]).latest_discovered, new)

    def test_the_four_standings_are_distinct(self) -> None:
        a, b, c, d = entry("a", "2026-01-01"), entry("b", "2026-02-01"), entry("c", "2026-03-01"), entry("d", "2026-04-01", lifecycle="retired")
        s = self.stand([a, b, c, d], qualified=lambda e: e.exact_model_id in {"a", "b"}, active="a")
        self.assertEqual((s.latest_discovered, s.latest_available, s.latest_qualified, s.active), (d, c, b, "a"))

    def test_retired_hidden_unavailable_and_unknown_access_are_not_available(self) -> None:
        good = entry("good", "2026-01-01")
        for kw in (dict(lifecycle="retired"), dict(lifecycle="hidden"), dict(lifecycle="unavailable"),
                   dict(access_status="unavailable"), dict(access_status="unknown")):
            newer = entry("newer", "2026-09-01", **kw)
            self.assertEqual(self.stand([good, newer]).latest_available, good, kw)

    def test_an_effort_the_model_does_not_support_is_not_available(self) -> None:
        self.assertIsNone(self.stand([entry("m", "2026-01-01", supported_efforts=["high"])]).latest_available)

    def test_a_qualification_never_revives_an_unavailable_model(self) -> None:
        good, retired = entry("good", "2026-01-01"), entry("old", "2026-09-01", lifecycle="retired")
        s = self.stand([good, retired], qualified=lambda e: True)
        self.assertEqual((s.latest_available, s.latest_qualified), (good, good))

    def test_release_times_with_and_without_an_offset_compare_as_utc(self) -> None:
        a, b = entry("a", "2026-01-01"), entry("b", "2026-02-01T00:00:00Z")
        self.assertEqual(self.stand([a, b]).latest_discovered, b)
        self.assertEqual(self.stand([b, a]).latest_discovered, b)
        c = entry("c", "2026-02-01T00:00:00+02:00")  # two hours before b in UTC
        self.assertEqual(self.stand([c, b]).latest_discovered, b)

    def test_other_families_and_providers_are_ignored(self) -> None:
        other = [entry("o", "2026-09-01", family="Opus"), entry("x", "2026-09-01", provider="Codex")]
        self.assertIsNone(self.stand(other).latest_discovered)

    def test_entries_without_a_release_time_are_listed_for_manual_classification(self) -> None:
        loose = catalog.normalize({k: v for k, v in raw("loose", "x").items() if k != "released_at"}, **META)
        s = self.stand([entry("m", "2026-01-01"), loose])
        self.assertEqual((s.latest_discovered.exact_model_id, s.unordered), ("m", (loose,)))

    def test_a_tie_for_latest_is_refused(self) -> None:
        with self.assertRaisesRegex(CatalogError, "ambiguous"):
            self.stand([entry("a", "2026-01-01"), entry("b", "2026-01-01")])


class QualificationTests(unittest.TestCase):
    def test_passing_needs_every_required_eval_and_no_regression(self) -> None:
        key = QualKey("m", "XHIGH", "p", "f", "s")
        self.assertTrue(QualResult(key, 20, 20, "e").passed)
        self.assertFalse(QualResult(key, 19, 20, "e").passed)
        self.assertFalse(QualResult(key, 0, 0, "e").passed)
        self.assertFalse(QualResult(key, 20, 20, "e", quality_regression=True).passed)

    def test_the_cache_is_keyed_by_every_component(self) -> None:
        c = cache(passing("m"))
        k = QualKey("m", "XHIGH", "orchestrator", "fp-1", "s1")
        self.assertTrue(c.is_qualified(k))
        for changed in (QualKey("n", "XHIGH", "orchestrator", "fp-1", "s1"), QualKey("m", "HIGH", "orchestrator", "fp-1", "s1"),
                        QualKey("m", "XHIGH", "writer", "fp-1", "s1"), QualKey("m", "XHIGH", "orchestrator", "fp-2", "s1"),
                        QualKey("m", "XHIGH", "orchestrator", "fp-1", "s2")):
            self.assertFalse(c.is_qualified(changed), changed)

    def test_a_failed_result_is_cached_as_not_qualified(self) -> None:
        c = cache(QualResult(QualKey("m", "XHIGH", "orchestrator", "fp-1", "s1"), 19, 20, "e"))
        self.assertFalse(c.is_qualified(QualKey("m", "XHIGH", "orchestrator", "fp-1", "s1")))

    def test_decisions_follow_section_3_item_5(self) -> None:
        inc, cand = entry("m-1", "2026-01-01"), entry("m-2", "2026-02-01")
        d = catalog.decide(inc, cand, passing("m-2"))
        self.assertEqual(d.action, "promote")
        d = catalog.decide(inc, cand, None)
        self.assertEqual(d.action, "needs-qualification")
        d = catalog.decide(inc, cand, QualResult(passing("m-2").key, 19, 20, "e"))
        self.assertEqual(d.action, "reject")
        self.assertIn("19", d.reason)
        self.assertIn("20", d.reason)
        d = catalog.decide(inc, cand, passing("m-2", quality_regression=True))
        self.assertEqual((d.action, "regression" in d.reason), ("reject", True))
        d = catalog.decide(inc, entry("m-3", "2026-03-01", lifecycle="retired"), passing("m-3"))
        self.assertEqual(d.action, "reject")
        self.assertEqual(catalog.decide(None, cand, passing("m-2")).action, "promote")
        with self.assertRaisesRegex(CatalogError, "not m-2"):
            catalog.decide(inc, cand, passing("someone-else"))


class SelectionTests(unittest.TestCase):
    def pick(self, entries, c, role=ORCH, **kw):
        return catalog.select_for_role(role, entries, c, **FP, **kw)

    def test_the_latest_qualified_model_wins_over_a_newer_unqualified_one(self) -> None:
        a, b = entry("m-1", "2026-01-01"), entry("m-2", "2026-02-01")
        self.assertEqual(self.pick([a, b], cache(passing("m-1"))), a)
        self.assertEqual(self.pick([a, b], cache(passing("m-1"), passing("m-2"))), b)

    def test_rt01_a_missing_xhigh_blocks_and_never_falls_back_to_another_family_or_effort(self) -> None:
        no_xhigh = entry("s", "2026-01-01", supported_efforts=["high"])
        opus = entry("o", "2026-01-01", family="Opus")
        c = cache(passing("s", "HIGH"), passing("o"))
        with self.assertRaises(RoleBlocked) as cm:
            self.pick([no_xhigh, opus], c)
        self.assertEqual(cm.exception.role_id, "main-orchestrator")

    def test_a_stale_qualification_does_not_make_an_unsupported_effort_usable(self) -> None:
        dropped = entry("s", "2026-01-01", supported_efforts=["high"])
        with self.assertRaises(RoleBlocked):
            self.pick([dropped], cache(passing("s", "XHIGH")))

    def test_other_providers_are_not_candidates(self) -> None:
        codex = entry("m", "2026-01-01", provider="Codex")
        with self.assertRaises(RoleBlocked):
            self.pick([codex], cache(passing("m")))

    def test_a_tie_blocks_the_role(self) -> None:
        a, b = entry("a", "2026-01-01"), entry("b", "2026-01-01")
        with self.assertRaisesRegex(RoleBlocked, "ambiguous"):
            self.pick([a, b], cache(passing("a"), passing("b")))

    def test_the_effective_model_and_effort_must_be_observed_and_equal(self) -> None:
        e = entry("m", "2026-01-01")
        catalog.verify_effective(ORCH, e, observed_model="m", observed_effort="xhigh")
        for model, effort in (("m", "high"), ("other", "xhigh"), (None, "xhigh"), ("m", None)):
            with self.assertRaises(RoleBlocked, msg=f"{model} {effort}"):
                catalog.verify_effective(ORCH, e, observed_model=model, observed_effort=effort)

    def test_rt02_catalogs_with_retired_models_and_no_credentials_never_promote_them(self) -> None:
        a = entry("m-1", "2026-01-01")
        retired = entry("m-2", "2026-02-01", lifecycle="retired")
        nocred = entry("m-3", "2026-03-01", access_status="unavailable")
        self.assertEqual(self.pick([a, retired, nocred], cache(passing("m-1"), passing("m-2"), passing("m-3"))), a)

    def test_rt03_a_failing_upgrade_keeps_the_incumbent_and_a_qualified_one_replaces_it(self) -> None:
        v1, v2, v3 = entry("v1", "2026-01-01"), entry("v2", "2026-02-01"), entry("v3", "2026-03-01")
        c = cache(passing("v1"))
        failed = QualResult(passing("v2").key, 19, 20, "held-out")
        self.assertEqual(catalog.decide(v1, v2, failed).action, "reject")
        c.put(failed)
        self.assertEqual(self.pick([v1, v2], c), v1)
        c.put(passing("v3"))
        self.assertEqual(catalog.decide(v1, v3, passing("v3")).action, "promote")
        self.assertEqual(self.pick([v1, v2, v3], c), v3)


if __name__ == "__main__":
    unittest.main()
