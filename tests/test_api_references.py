# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every flag and variable the builders use is backed by an ApiReference record (HIVESOS.md section 7.4)."""
import json
import os
import re
import sys
import unittest
from pathlib import Path

from hivesos import argv, schema

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "docs" / "api-references"
OFFICIAL_HOSTS = {"code.claude.com", "learn.chatgpt.com", "developers.openai.com"}
EXPECTED = {"claude-code-headless-call", "claude-code-environment-variables", "claude-code-subagent-frontmatter",
            "codex-exec-call", "codex-api-key-variables", "codex-app-server-model-list"}
UUID = "123e4567-e89b-42d3-a456-426614174000"
REFS = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(DIR.glob("*.json"))}


def blob(doc: dict) -> str:
    return " ".join(str(v) for v in doc.values())


def named(flag: str, text: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", text) is not None


class ReferenceRecordTests(unittest.TestCase):
    def test_the_expected_records_exist(self) -> None:
        self.assertEqual(set(REFS), EXPECTED)

    def test_each_record_is_a_valid_api_reference_that_matches(self) -> None:
        for name, doc in REFS.items():
            self.assertEqual(schema.validate_record(doc), [], name)
            self.assertEqual((doc["record_type"], doc["verdict"]), ("api-reference", "matches"), name)

    def test_each_source_is_an_official_https_page_with_a_hash_and_a_time(self) -> None:
        for name, doc in REFS.items():
            url = doc["official_url"]
            self.assertTrue(url.startswith("https://"), name)
            self.assertIn(url.split("/")[2], OFFICIAL_HOSTS, name)
            self.assertRegex(doc["content_sha_256"], r"^[0-9a-f]{64}$", name)
            self.assertTrue(doc["retrieval_timestamp"].startswith("2026-12-02T"), name)
            self.assertIn("no live provider call", doc["limitations"].lower(), name)


class BuilderTraceTests(unittest.TestCase):
    def test_every_claude_flag_the_builder_can_emit_is_recorded(self) -> None:
        a = argv.claude_argv(sys.executable, model="m", effort="high", allowed_tools=["Read"], disallowed_tools=["Edit"], safe_mode=True,
                             session_id=UUID, add_dirs=[os.path.dirname(sys.executable)])
        text = REFS["claude-code-headless-call"]["parameters"]
        flags = {x for x in a if x.startswith("-") and x != "-"}
        self.assertGreaterEqual(len(flags), 11)
        for f in flags:
            self.assertTrue(named(f, text), f"{f} is not in the claude-code-headless-call record")

    def test_every_codex_flag_the_builder_can_emit_is_recorded(self) -> None:
        d = os.path.dirname(sys.executable)
        a = argv.codex_exec_argv(sys.executable, model="m", effort="high", sandbox="workspace-write", workdir=d, output_schema=sys.executable,
                                 last_message_file=sys.executable, skip_git_repo_check=True, ignore_user_config=True)
        text = REFS["codex-exec-call"]["parameters"]
        for word in ("exec", "model_reasoning_effort"):
            self.assertIn(word, text, word)
        flags = {x for x in a if x.startswith("-") and x != "-"}
        self.assertGreaterEqual(len(flags), 9)
        for f in flags:
            self.assertTrue(named(f, text), f"{f} is not in the codex-exec-call record")

    def test_every_stripped_or_set_variable_is_recorded(self) -> None:
        rec = REFS["claude-code-environment-variables"]
        for name in sorted(argv.CLAUDE_BILLING | argv.CLAUDE_IDENTITY) + ["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"]:
            self.assertIn(name, rec["parameters"], name)
        self.assertIn("v2.1.217 or later", rec["enums_and_constraints_read"])
        keys = REFS["codex-api-key-variables"]["parameters"]
        for name in sorted(argv.CODEX_BILLING):
            self.assertIn(name, keys, name)

    def test_the_documented_enums_the_builder_relies_on_are_in_the_records(self) -> None:
        text = REFS["claude-code-headless-call"]["enums_and_constraints_read"]
        for word in sorted(argv.CLAUDE_EFFORTS) + ["stream-json", "json", "acceptEdits", "dontAsk", "plan", "bypassPermissions", "UUID"]:
            self.assertIn(word, text, word)
        x = REFS["codex-exec-call"]["enums_and_constraints_read"]
        for word in ("read-only", "workspace-write", "danger-full-access", "thread.started", "turn.completed"):
            self.assertIn(word, x, word)

    def test_the_app_server_record_names_the_pagination_fields_and_the_platform_field(self) -> None:
        text = REFS["codex-app-server-model-list"]["parameters"]
        for word in ("model/list", "cursor", "nextCursor", "includeHidden", "limit", "modelProvider", "initialize", "initialized", "platformOs"):
            self.assertIn(word, text, word)


if __name__ == "__main__":
    unittest.main()
