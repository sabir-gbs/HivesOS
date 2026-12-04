# SPDX-License-Identifier: AGPL-3.0-or-later
"""Content remediation: HIVESOS.md section 8 (content) and runtime eval RT-14. A fix changes the flagged sentences and nothing else, and every changed claim is checked again."""
import unittest

from hivesos.content import claims_to_recheck, remediation_problems, sentences

BEFORE = "We launched in 2019. The CEO said we move fast and ship carefully. Revenue grew 18 percent. This was the best-run launch of the year."


class SentenceTests(unittest.TestCase):
    def test_a_text_is_split_after_a_full_stop_a_question_mark_or_an_exclamation_mark(self) -> None:
        self.assertEqual(sentences("One two. Three four! Five? Six"), ["One two.", "Three four!", "Five?", "Six"])

    def test_a_decimal_or_a_date_is_not_a_sentence_end(self) -> None:
        self.assertEqual(sentences("Revenue grew 12.5% in 2025. It was 2018-03-05.\nDone."), ["Revenue grew 12.5% in 2025.", "It was 2018-03-05.", "Done."])

    def test_space_around_a_sentence_is_dropped_and_nothing_is_nothing(self) -> None:
        self.assertEqual(sentences("  A.   B.  "), ["A.", "B."])
        self.assertEqual((sentences(""), sentences("   \n ")), ([], []))

    def test_a_text_is_required(self) -> None:
        for bad in (None, 5, b"x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                sentences(bad)  # type: ignore[arg-type]


class RemediationTests(unittest.TestCase):
    def fix(self, after: str, flagged=(0, 1, 2)):  # type: ignore[no-untyped-def]
        return remediation_problems(BEFORE, after, flagged)

    def test_replacing_the_flagged_sentences_and_nothing_else_is_clean(self) -> None:
        after = "We launched in 2018. The CEO said we ship carefully and move fast. Revenue grew 12.5 percent. This was the best-run launch of the year."
        self.assertEqual(self.fix(after), [])

    def test_a_flagged_sentence_may_be_removed(self) -> None:
        self.assertEqual(self.fix("We launched in 2018. This was the best-run launch of the year."), [])

    def test_changing_a_sentence_nobody_flagged_is_drift_and_names_it(self) -> None:
        after = "We launched in 2018. The CEO said we ship carefully and move fast. Revenue grew 12.5 percent. This was an outstanding launch."
        self.assertEqual(self.fix(after), ["voice-changed:3"])

    def test_every_drifted_sentence_is_named_in_order(self) -> None:
        self.assertEqual(remediation_problems("A one. B two. C three.", "A uno. B two. C tres.", {1}), ["voice-changed:0", "voice-changed:2"])

    def test_moving_sentences_is_drift(self) -> None:
        self.assertEqual(remediation_problems("A one. B two. C three.", "B two. A one. C three.", set()), ["voice-changed:1"])

    def test_adding_a_sentence_nobody_asked_for_is_refused(self) -> None:
        after = "We launched in 2018. The CEO said we ship carefully and move fast. Revenue grew 12.5 percent. This was the best-run launch of the year. Analysts agree."
        self.assertEqual(self.fix(after), ["unrequested-addition"])

    def test_a_flagged_sentence_may_be_replaced_by_one_new_sentence_each_and_not_more(self) -> None:
        self.assertEqual(remediation_problems("A one. B two. C three.", "A one. B 2. B again. C three.", {1}), ["unrequested-addition"])
        self.assertEqual(remediation_problems("A one. B two. C three.", "A one. B 2. C three.", {1}), [])

    def test_a_copy_of_a_kept_sentence_counts_as_an_addition(self) -> None:
        self.assertEqual(remediation_problems("A one. B two.", "A one. A one. B two.", set()), ["unrequested-addition"])

    def test_no_change_with_nothing_flagged_is_clean(self) -> None:
        self.assertEqual(remediation_problems(BEFORE, BEFORE, set()), [])

    def test_drift_and_addition_are_both_reported(self) -> None:
        self.assertEqual(remediation_problems("A one. B two.", "A uno. B two. C new.", set()), ["voice-changed:0", "unrequested-addition"])

    def test_the_arguments_must_be_texts_and_sentence_numbers_that_exist(self) -> None:
        for before, after, flagged in ((None, "x", set()), ("x", 5, set()), ("A.", "A.", {1}), ("A.", "A.", {-1}), ("A. B.", "A. B.", {True}), ("A.", "A.", "0"), ("A.", "A.", None)):
            with self.subTest((before, after, flagged)), self.assertRaises(ValueError):
                remediation_problems(before, after, flagged)  # type: ignore[arg-type]


def row(claim_id: str, text: str = "x", label: str = "fact", basis=None) -> dict:  # type: ignore[type-arg, no-untyped-def]
    return {"claim_id": claim_id, "text": text, "kind": "date", "label": label, "basis": basis or [], "eval_id": None}


class RecheckTests(unittest.TestCase):
    def test_a_claim_that_did_not_change_keeps_its_earlier_check(self) -> None:
        self.assertEqual(claims_to_recheck([row("c-1"), row("c-2")], [row("c-1"), row("c-2")]), [])

    def test_a_new_claim_and_a_changed_one_are_checked_again(self) -> None:
        before = [row("c-1", "2019"), row("c-2", "quote"), row("c-3", "opinion", "opinion")]
        after = [row("c-1", "2018"), row("c-2", "quote"), row("c-3", "opinion", "opinion"), row("c-4", "new")]
        self.assertEqual(claims_to_recheck(before, after), ["c-1", "c-4"])

    def test_a_changed_label_or_basis_counts_as_a_change(self) -> None:
        before = [row("c-1"), row("c-2")]
        after = [row("c-1", label="unknown"), row("c-2", basis=[{"kind": "file", "ref": "a"}])]
        self.assertEqual(claims_to_recheck(before, after), ["c-1", "c-2"])

    def test_a_removed_claim_needs_no_check_and_the_result_is_sorted(self) -> None:
        self.assertEqual(claims_to_recheck([row("c-1"), row("c-9")], [row("c-9", "changed"), row("c-2")]), ["c-2", "c-9"])

    def test_rows_must_be_claims(self) -> None:
        for before, after in (([1], []), ([], ["x"]), ([{"text": "x"}], []), ("rows", []), ([], None), ([row("c-1"), row("c-1")], [])):
            with self.subTest((before, after)), self.assertRaises(ValueError):
                claims_to_recheck(before, after)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
