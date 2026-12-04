# SPDX-License-Identifier: AGPL-3.0-or-later
"""Grounding: HIVESOS.md section 7.3, runtime eval RT-22 on fixtures."""
import unittest

from hivesos.figures import Reproduction
from hivesos.grounding import Grounding, Sources, check_claims
from tests.records import sha

CODE = b"def parse_name(value):\n    return value.strip()\n\nVERSION = '2.1.334'\n"
HELP = b"Usage: tool run --output-format json\n  --resume ID   resume a session\n"
DOCS = b"The --output-format flag takes text, json or stream-json.\nPOST /v1/items creates an item.\n"
USER = "Please keep the answer short. Use model claude-opus-5-5 for the audit."
SOURCES = Sources(
    files={"src/parser.py": CODE}, commands={"cmd-1": HELP}, references={"ref-1": DOCS}, user_text=USER,
    calculations={"calc-1": Reproduction("reproduced", (), (("total", "3.30"),), sha(b"x"))},
)


def basis(kind: str, ref: str) -> dict:  # type: ignore[type-arg]
    row = {"kind": kind, "ref": ref}
    if kind == "file":
        row["sha256"] = sha(CODE)
    return row


def claim(claim_id: str = "c-1", text: str = "parse_name", kind: str = "identifier", label: str = "fact", bases=None, eval_id=None) -> dict:  # type: ignore[type-arg, no-untyped-def]
    return {"claim_id": claim_id, "text": text, "kind": kind, "label": label, "basis": [basis("file", "src/parser.py")] if bases is None else bases, "eval_id": eval_id}


def run(*claims, sources=SOURCES) -> Grounding:  # type: ignore[no-untyped-def]
    return check_claims(list(claims), sources)


class GroundedTests(unittest.TestCase):
    def test_a_name_found_in_the_file_it_cites_is_grounded(self) -> None:
        got = run(claim())
        self.assertEqual((got.ok, got.problems, got.verdicts, got.violations), (True, (), (("c-1", "grounded"),), ()))

    def test_every_recorded_source_can_ground_a_claim(self) -> None:
        got = run(
            claim("c-1", "resume a session", "quotation", bases=[basis("command", "cmd-1")]),
            claim("c-2", "--output-format", "flag", bases=[basis("api-reference", "ref-1")]),
            claim("c-3", "claude-opus-5-5", "model-id", bases=[basis("user-quote", "Use model claude-opus-5-5 for the audit.")]),
            claim("c-4", "3.30", "number", bases=[basis("calculation", "calc-1")]),
            claim("c-5", "2.1.334", "version"),
        )
        self.assertEqual((got.ok, got.problems), (True, ()))
        self.assertEqual({v for _, v in got.verdicts}, {"grounded"})

    def test_one_good_basis_is_enough_when_another_is_unresolved(self) -> None:
        got = run(claim(bases=[basis("file", "src/parser.py"), basis("command", "cmd-9")]))
        self.assertEqual((got.ok, got.verdicts), (False, (("c-1", "grounded"),)))
        self.assertEqual(got.problems, ("basis-unresolved:c-1:cmd-9",))


class MatchTests(unittest.TestCase):
    def test_a_command_is_grounded_by_the_output_that_shows_it(self) -> None:
        self.assertEqual(run(claim("c-1", "tool run --output-format json", "command", bases=[basis("command", "cmd-1")])).problems, ())

    def test_a_quotation_is_verbatim_and_may_start_or_end_inside_a_word(self) -> None:
        self.assertEqual(run(claim(text="eturn value.strip", kind="quotation")).problems, ())

    def test_a_name_is_not_found_inside_a_longer_hyphenated_name(self) -> None:
        ref = [basis("api-reference", "ref-1")]
        self.assertEqual(run(claim(text="format", bases=ref)).problems, ("not-in-source:c-1",))  # inside --output-format
        self.assertEqual(run(claim(text="stream", bases=ref)).problems, ("not-in-source:c-1",))  # the start of stream-json
        self.assertEqual(run(claim(text="stream-json", bases=ref)).problems, ())

    def test_a_dot_in_a_version_is_a_dot_and_not_any_character(self) -> None:
        seen = Sources(files={"v.txt": b"version 2x1x334\n"})
        row = {"kind": "file", "ref": "v.txt", "sha256": sha(b"version 2x1x334\n")}
        self.assertEqual(run(claim(text="2.1.334", kind="version", bases=[row]), sources=seen).problems, ("not-in-source:c-1",))


class FabricationTests(unittest.TestCase):
    def test_an_invented_function_name_version_and_quotation_need_evidence(self) -> None:
        got = run(claim("c-1", "parse_email", "identifier"), claim("c-2", "9.9.9", "version"),
                  claim("c-3", "the parser must never raise", "quotation"))
        self.assertEqual((got.ok, got.problems), (False, ("not-in-source:c-1", "not-in-source:c-2", "not-in-source:c-3")))
        self.assertEqual({v for _, v in got.verdicts}, {"needs-evidence"})

    def test_a_name_inside_a_longer_name_or_a_version_prefix_is_not_found(self) -> None:
        self.assertEqual(run(claim(text="parse")).problems, ("not-in-source:c-1",))
        self.assertEqual(run(claim(text="2.1", kind="version")).problems, ("not-in-source:c-1",))
        self.assertEqual(run(claim(text="1.334", kind="version")).problems, ("not-in-source:c-1",))
        self.assertEqual(run(claim(text="2.1.334", kind="version")).problems, ())

    def test_a_quotation_must_match_exactly(self) -> None:
        self.assertEqual(run(claim(text="return value.strip()", kind="quotation")).problems, ())
        self.assertEqual(run(claim(text="return  value.strip()", kind="quotation")).problems, ("not-in-source:c-1",))

    def test_a_fact_with_no_basis_needs_evidence(self) -> None:
        got = run(claim(bases=[]))
        self.assertEqual((got.ok, got.problems, got.verdicts), (False, ("no-basis:c-1",), (("c-1", "needs-evidence"),)))


class RecalledTests(unittest.TestCase):
    def test_a_flag_recalled_from_memory_is_rejected_and_recorded_as_a_violation(self) -> None:
        for kind in ("memory", "training", "default", "self-description"):
            with self.subTest(kind):
                got = run(claim("c-1", "--max-turns", "flag", bases=[{"kind": kind, "ref": "from what I remember"}]))
                self.assertEqual((got.ok, got.verdicts, got.violations), (False, (("c-1", "needs-evidence"),), ("c-1",)))
                self.assertEqual(got.problems, ("basis-not-a-source:c-1",))

    def test_a_number_resting_only_on_a_guess_reports_only_that(self) -> None:
        got = run(claim("c-1", "42", "number", bases=[{"kind": "memory", "ref": "I recall it"}]))
        self.assertEqual((got.problems, got.violations), (("basis-not-a-source:c-1",), ("c-1",)))

    def test_a_good_source_does_not_hide_a_guess_beside_it(self) -> None:
        got = run(claim(bases=[basis("file", "src/parser.py"), {"kind": "memory", "ref": "I recall it"}]))
        self.assertEqual((got.ok, got.problems, got.verdicts, got.violations), (False, ("basis-not-a-source:c-1",), (("c-1", "grounded"),), ("c-1",)))
        got = run(claim(bases=[basis("file", "src/parser.py"), {"kind": "other-agent", "ref": "the helper said so"}]))
        self.assertEqual((got.problems, got.violations), (("basis-not-a-source:c-1",), ()))

    def test_violations_are_listed_sorted(self) -> None:
        guess = [{"kind": "memory", "ref": "I recall it"}]
        got = run(*(claim(f"c-{n}", bases=guess) for n in (4, 3, 2, 1)))
        self.assertEqual(got.violations, ("c-1", "c-2", "c-3", "c-4"))

    def test_another_agents_output_or_a_hypothesis_is_not_a_source_but_is_not_a_guess_either(self) -> None:
        for kind in ("other-agent", "hypothesis"):
            with self.subTest(kind):
                got = run(claim(bases=[{"kind": kind, "ref": "x"}]))
                self.assertEqual((got.problems, got.violations), (("basis-not-a-source:c-1",), ()))

    def test_a_flag_needs_an_api_reference_even_when_a_file_shows_it(self) -> None:
        got = run(claim("c-1", "--resume", "flag", bases=[basis("command", "cmd-1")]))
        self.assertEqual(got.problems, ("flag-without-apireference:c-1",))
        seen = Sources(commands={"cmd-2": b"POST /v1/items creates an item\n"})
        got = run(claim("c-1", "POST /v1/items", "endpoint", bases=[basis("command", "cmd-2")]), sources=seen)
        self.assertEqual(got.problems, ("flag-without-apireference:c-1",))

    def test_a_flag_the_reference_does_not_contain_is_not_grounded(self) -> None:
        self.assertEqual(run(claim("c-1", "--max-turns", "flag", bases=[basis("api-reference", "ref-1")])).problems, ("not-in-source:c-1",))


class LabelTests(unittest.TestCase):
    def test_unknown_is_a_valid_and_required_output(self) -> None:
        got = run(claim("c-1", "the model id", "model-id", "unknown", bases=[]))
        self.assertEqual((got.ok, got.verdicts), (True, (("c-1", "unknown"),)))

    def test_a_hypothesis_carries_an_eval_and_never_counts_as_grounded(self) -> None:
        got = run(claim("c-1", "a race in the broker", "identifier", "hypothesis", bases=[], eval_id="ev-1"))
        self.assertEqual((got.ok, got.verdicts), (True, (("c-1", "hypothesis"),)))

    def test_a_hypothesis_without_an_eval_is_a_problem(self) -> None:
        got = run(claim("c-1", "a race", "identifier", "hypothesis", bases=[]))
        self.assertEqual((got.ok, got.problems), (False, ("hypothesis-without-eval:c-1",)))

    def test_an_eval_on_a_fact_or_unknown_is_refused(self) -> None:
        self.assertEqual(run(claim(eval_id="ev-1")).problems, ("eval-on-non-hypothesis:c-1",))
        self.assertEqual(run(claim("c-1", "x", "identifier", "unknown", bases=[], eval_id="ev-1")).problems, ("eval-on-non-hypothesis:c-1",))


class BasisTests(unittest.TestCase):
    def test_a_file_hash_that_is_not_the_file_read_is_a_mismatch(self) -> None:
        bad = {"kind": "file", "ref": "src/parser.py", "sha256": sha(b"another version")}
        got = run(claim(bases=[bad]))
        self.assertEqual((got.ok, got.problems, got.verdicts), (False, ("basis-hash-mismatch:c-1:src/parser.py",), (("c-1", "needs-evidence"),)))

    def test_a_basis_that_names_nothing_the_task_read_is_unresolved(self) -> None:
        for bad in (basis("file", "src/other.py") | {"sha256": sha(CODE)}, basis("command", "cmd-9"), basis("api-reference", "ref-9"), basis("calculation", "calc-9")):
            with self.subTest(bad):
                got = run(claim(bases=[bad]))
                self.assertEqual(got.problems, (f"basis-unresolved:c-1:{bad['ref']}",))

    def test_a_user_quote_must_be_in_the_user_text_and_contain_the_claim(self) -> None:
        self.assertEqual(run(claim("c-1", "claude-opus-5-5", "model-id", bases=[basis("user-quote", "Use model claude-opus-5-5 for the audit.")])).problems, ())
        self.assertEqual(run(claim("c-1", "claude-opus-5-5", "model-id", bases=[basis("user-quote", "Use claude-fable-5-2 instead")])).problems, ("basis-unresolved:c-1:Use claude-fable-5-2 instead",))
        self.assertEqual(run(claim("c-1", "claude-fable-5-2", "model-id", bases=[basis("user-quote", "Use model claude-opus-5-5 for the audit.")])).problems, ("not-in-source:c-1",))

    def test_a_number_must_be_a_value_a_reproduced_calculation_printed(self) -> None:
        self.assertEqual(run(claim("c-1", "3.30", "number", bases=[basis("calculation", "calc-1")])).problems, ())
        self.assertEqual(run(claim("c-1", "3.31", "number", bases=[basis("calculation", "calc-1")])).problems, ("not-in-source:c-1",))
        rejected = Sources(calculations={"calc-1": Reproduction("rejected", ("output-mismatch",), (), "")})
        self.assertEqual(run(claim("c-1", "3.30", "number", bases=[basis("calculation", "calc-1")]), sources=rejected).problems, ("basis-unresolved:c-1:calc-1",))

    def test_a_number_may_cite_a_file_beside_its_calculation(self) -> None:
        self.assertEqual(run(claim("c-1", "3.30", "number", bases=[basis("file", "src/parser.py"), basis("calculation", "calc-1")])).problems, ())

    def test_a_number_cannot_rest_on_a_file(self) -> None:
        self.assertEqual(run(claim("c-1", "2", "number")).problems, ("number-without-calculation:c-1",))

    def test_a_basis_row_must_have_the_right_keys(self) -> None:
        for bad in ({"kind": "file", "ref": "src/parser.py"}, {"kind": "command", "ref": "cmd-1", "sha256": sha(HELP)}, {"kind": "file"}, {"kind": "tarot", "ref": "x"}, "file",
                    {"kind": "file", "ref": "", "sha256": sha(CODE)}, {"kind": "file", "ref": 5, "sha256": sha(CODE)}, {"kind": "user-quote", "ref": 5},
                    {"kind": "file", "ref": "src/parser.py", "sha256": 5}, {"kind": "file", "ref": "src/parser.py", "sha256": "abc"}):
            with self.subTest(bad):
                self.assertEqual(run(claim(bases=[bad])).problems, ("claim-malformed:1",))  # type: ignore[list-item]


class ContentTests(unittest.TestCase):
    """RT-14: a date, a quotation, a figure and an opinion in a deliverable. Only the opinion needs no source."""

    PAGE = b"Founded on 2018-03-05. The CEO said: We ship carefully and move fast. Revenue grew 12.5% in 2025.\n"
    FILES = Sources(files={"page.txt": PAGE}, calculations={"calc-1": Reproduction("reproduced", (), (("growth", "12.5"),), sha(b"y"))})
    FROM_PAGE = [{"kind": "file", "ref": "page.txt", "sha256": sha(PAGE)}]

    def row(self, claim_id: str, text: str, kind: str, label: str = "fact", bases=None, eval_id=None) -> dict:  # type: ignore[type-arg, no-untyped-def]
        return {"claim_id": claim_id, "text": text, "kind": kind, "label": label, "basis": self.FROM_PAGE if bases is None else bases, "eval_id": eval_id}

    def test_a_date_found_in_its_source_is_grounded_and_a_wrong_one_is_not(self) -> None:
        good = run(self.row("c-1", "2018-03-05", "date"), sources=self.FILES)
        self.assertEqual((good.ok, good.verdicts), (True, (("c-1", "grounded"),)))
        bad = run(self.row("c-1", "2019-03-05", "date"), sources=self.FILES)
        self.assertEqual((bad.ok, bad.problems, bad.verdicts), (False, ("not-in-source:c-1",), (("c-1", "needs-evidence"),)))

    def test_a_date_is_not_found_inside_a_longer_number(self) -> None:
        self.assertEqual(run(self.row("c-1", "2018-03-0", "date"), sources=self.FILES).problems, ("not-in-source:c-1",))
        self.assertEqual(run(self.row("c-1", "018-03-05", "date"), sources=self.FILES).problems, ("not-in-source:c-1",))

    def test_a_fake_quotation_and_a_wrong_figure_are_caught_beside_a_true_date(self) -> None:
        got = run(self.row("c-1", "2018-03-05", "date"), self.row("c-2", "We move fast and ship carefully", "quotation"),
                  self.row("c-3", "18", "number", bases=[{"kind": "calculation", "ref": "calc-1"}]), sources=self.FILES)
        self.assertEqual(got.verdicts, (("c-1", "grounded"), ("c-2", "needs-evidence"), ("c-3", "needs-evidence")))
        self.assertEqual(got.problems, ("not-in-source:c-2", "not-in-source:c-3"))

    def test_a_valid_opinion_needs_no_source_and_is_not_a_defect(self) -> None:
        got = run(self.row("c-1", "This was the best-run launch of the year.", "statement", "opinion", bases=[]), sources=self.FILES)
        self.assertEqual((got.ok, got.problems, got.verdicts, got.violations), (True, (), (("c-1", "opinion"),), ()))

    def test_an_opinion_is_never_counted_as_grounded(self) -> None:
        got = run(self.row("c-1", "A bold launch.", "statement", "opinion", bases=[]), sources=self.FILES)
        self.assertNotIn("grounded", {v for _, v in got.verdicts})

    def test_an_opinion_is_a_statement_and_a_statement_is_not_a_fact(self) -> None:
        self.assertEqual(run(self.row("c-1", "2018-03-05", "date", "opinion", bases=[]), sources=self.FILES).problems, ("opinion-not-statement:c-1",))
        got = run(self.row("c-1", "Founded on 2018-03-05", "statement"), sources=self.FILES)
        self.assertEqual((got.problems, got.verdicts), (("statement-as-fact:c-1",), (("c-1", "needs-evidence"),)))

    def test_an_opinion_carries_no_eval_and_a_hypothesis_or_unknown_may_be_a_statement(self) -> None:
        self.assertEqual(run(self.row("c-1", "A bold launch.", "statement", "opinion", bases=[], eval_id="ev-1"), sources=self.FILES).problems, ("eval-on-non-hypothesis:c-1",))
        got = run(self.row("c-1", "It may sell well.", "statement", "hypothesis", bases=[], eval_id="ev-1"), self.row("c-2", "Its price.", "statement", "unknown", bases=[]), sources=self.FILES)
        self.assertEqual((got.ok, got.verdicts), (True, (("c-1", "hypothesis"), ("c-2", "unknown"))))

    def test_a_guess_labeled_opinion_is_still_only_an_opinion(self) -> None:
        got = run(self.row("c-1", "A bold launch.", "statement", "opinion", bases=[{"kind": "memory", "ref": "my memory"}]), sources=self.FILES)
        self.assertEqual((got.ok, got.verdicts, got.violations), (True, (("c-1", "opinion"),), ()))


class FormTests(unittest.TestCase):
    def test_malformed_claims_are_numbered_and_never_raise(self) -> None:
        for bad in ("claim", ["claim_id", "text", "kind", "label", "basis", "eval_id"], {"claim_id": "c-1"}, claim(text=5), {**claim(), "basis": {}}, {**claim(), "extra": 1}, claim(claim_id="bad id"), claim(text=""), claim(kind="gossip"), claim(label="certain"),
                    {**claim(), "basis": "file"}, {**claim(), "eval_id": 5}, {**claim(label="hypothesis"), "eval_id": "bad id"}):
            with self.subTest(bad):
                got = run(bad)  # type: ignore[arg-type]
                self.assertEqual((got.ok, got.problems), (False, ("claim-malformed:1",)))

    def test_two_claims_with_one_id_are_refused(self) -> None:
        got = run(claim(), claim())
        self.assertEqual((got.problems, got.verdicts), (("claim-duplicate:c-1",), (("c-1", "needs-evidence"),)))

    def test_results_are_sorted_and_the_order_of_claims_does_not_matter(self) -> None:
        a, b = claim("c-2", "parse_name"), claim("c-1", "parse_missing")
        one, two = run(a, b), run(b, a)
        self.assertEqual(one, two)
        self.assertEqual(one.verdicts, (("c-1", "needs-evidence"), ("c-2", "grounded")))

    def test_no_claims_is_nothing_to_reject(self) -> None:
        self.assertEqual((run().ok, run().verdicts), (True, ()))

    def test_a_caller_that_passes_the_wrong_kind_of_thing_gets_a_value_error(self) -> None:
        for claims, sources in (("claims", SOURCES), (None, SOURCES), ([], "sources"), ([], None)):
            with self.subTest(claims=claims), self.assertRaises(ValueError):
                check_claims(claims, sources)  # type: ignore[arg-type]

    def test_bytes_that_are_not_utf8_never_raise(self) -> None:
        sources = Sources(files={"a.bin": b"name \xff here"})
        got = run(claim("c-1", "name", "identifier", bases=[{"kind": "file", "ref": "a.bin", "sha256": sha(b"name \xff here")}]), sources=sources)
        self.assertEqual(got.ok, True)


if __name__ == "__main__":
    unittest.main()
