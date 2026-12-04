# SPDX-License-Identifier: AGPL-3.0-or-later
"""Secret finding and redaction: HIVESOS.md section 4 (no credentials in prompts or logs) and RT-17."""
import unittest

from hivesos import redact
from tests.fakes import pem

KEY_VALUE = "k3y-value-0123456789"
TOKEN_VALUE = "tok_ABCDEFGH12345678"


class FindTests(unittest.TestCase):
    def test_a_credential_value_found_in_text_is_reported_by_variable_name_only(self) -> None:
        env = {"SERVICE_API_KEY": KEY_VALUE, "PATH": "/usr/bin"}
        found = redact.find_secrets(f"please use {KEY_VALUE} for the call", env)
        self.assertEqual(found, ["env:SERVICE_API_KEY"])
        self.assertNotIn(KEY_VALUE, " ".join(found))

    def test_text_without_a_secret_has_no_findings(self) -> None:
        self.assertEqual(redact.find_secrets("audit the snapshot and report", {"SERVICE_API_KEY": KEY_VALUE}), [])
        self.assertEqual(redact.find_secrets("", {}), [])

    def test_only_variables_whose_name_says_credential_count(self) -> None:
        for name in ("MY_TOKEN", "my_secret", "DB_PASSWORD", "DB_PASSWD", "AWS_SECRET_ACCESS_KEY", "KEY", "SIGNING_KEY_ID", "SERVICE_CREDENTIALS", "SERVICE_CREDENTIAL"):
            self.assertEqual(redact.find_secrets(KEY_VALUE, {name: KEY_VALUE}), [f"env:{name}"], name)
        for name in ("MONKEY", "KEYBOARD", "PATH", "HOME", "TOKENIZER", "USER_NAME", "SSH_AUTH_SOCK"):
            self.assertEqual(redact.find_secrets(KEY_VALUE, {name: KEY_VALUE}), [], name)

    def test_short_values_are_ignored_because_they_match_ordinary_words(self) -> None:
        self.assertEqual(redact.find_secrets("abc1234 abc1234", {"X_TOKEN": "abc1234"}), [])
        self.assertEqual(redact.find_secrets("abc12345", {"X_TOKEN": "abc12345"}), ["env:X_TOKEN"])

    def test_every_matching_variable_is_reported_in_name_order_once(self) -> None:
        env = {"B_TOKEN": TOKEN_VALUE, "A_API_KEY": KEY_VALUE, "C_TOKEN": TOKEN_VALUE}
        self.assertEqual(redact.find_secrets(f"{KEY_VALUE} {TOKEN_VALUE} {TOKEN_VALUE}", env), ["env:A_API_KEY", "env:B_TOKEN", "env:C_TOKEN"])

    def test_non_text_values_in_the_environment_do_not_crash(self) -> None:
        self.assertEqual(redact.find_secrets("x", {"A_TOKEN": None, "B_TOKEN": 5}), [])  # type: ignore[dict-item]

    def test_private_key_blocks_are_found_whatever_their_label(self) -> None:
        for label in ("PRIVATE KEY", "ENCRYPTED PRIVATE KEY", "RSA PRIVATE KEY", "OPENSSH PRIVATE KEY"):
            self.assertEqual(redact.find_secrets(f"-----BEGIN {label}-----\nAAAA\n", {}), ["private-key-block"], label)

    def test_public_material_is_not_a_private_key(self) -> None:
        for label in ("CERTIFICATE", "PUBLIC KEY", "CERTIFICATE REQUEST"):
            self.assertEqual(redact.find_secrets(f"-----BEGIN {label}-----\nAAAA\n-----END {label}-----", {}), [], label)

    def test_a_key_value_and_a_key_block_are_both_reported(self) -> None:
        text = f"{KEY_VALUE}\n" + pem("PRIVATE KEY")
        self.assertEqual(redact.find_secrets(text, {"X_API_KEY": KEY_VALUE}), ["env:X_API_KEY", "private-key-block"])


class RedactTests(unittest.TestCase):
    def test_a_value_is_replaced_everywhere_by_its_variable_name(self) -> None:
        out = redact.redact(f"a {KEY_VALUE} b {KEY_VALUE}", {"X_API_KEY": KEY_VALUE})
        self.assertEqual(out, "a [REDACTED:env:X_API_KEY] b [REDACTED:env:X_API_KEY]")

    def test_the_longer_value_wins_when_one_value_contains_another(self) -> None:
        env = {"A_TOKEN": "abcdefgh", "B_TOKEN": "abcdefgh-and-more"}  # alphabetical order would remove the short one first
        out = redact.redact("see abcdefgh-and-more now", env)
        self.assertEqual(out, "see [REDACTED:env:B_TOKEN] now")
        self.assertNotIn("and-more", out)

    def test_a_key_block_is_removed_through_its_end_line_or_to_the_end_of_a_truncated_text(self) -> None:
        whole = "before\n" + pem("RSA PRIVATE KEY", "AAAA\nBBBB") + "\nafter"
        self.assertEqual(redact.redact(whole, {}), "before\n[REDACTED:private-key-block]\nafter")
        cut = "before\n" + pem("PRIVATE KEY", "AAAA\nBBBB", end=False)
        self.assertEqual(redact.redact(cut, {}), "before\n[REDACTED:private-key-block]")

    def test_clean_text_is_returned_unchanged(self) -> None:
        text = "nothing secret here\n-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"
        self.assertEqual(redact.redact(text, {"X_API_KEY": KEY_VALUE}), text)

    def test_redacted_text_never_contains_a_found_secret(self) -> None:
        env = {"X_API_KEY": KEY_VALUE, "Y_TOKEN": TOKEN_VALUE}
        text = f"{KEY_VALUE}{TOKEN_VALUE} [{TOKEN_VALUE}] {KEY_VALUE}"
        out = redact.redact(text, env)
        self.assertEqual(redact.find_secrets(out, env), [])
        self.assertNotIn(KEY_VALUE, out)
        self.assertNotIn(TOKEN_VALUE, out)

    def test_non_string_text_is_refused(self) -> None:
        with self.assertRaises(TypeError):
            redact.redact(b"bytes", {})  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            redact.find_secrets(None, {})  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
