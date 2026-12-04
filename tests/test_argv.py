# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument and environment builders for the Claude Code and Codex adapters (HIVESOS.md sections 4, 4.1 and 7.4).

Every flag, enum and variable here was read from the installed client's help or the official documentation on
2026-12-02. docs/api-references/ records the sources. The builders refuse anything not documented.
"""
import os
import sys
import unittest

from hivesos import argv
from hivesos.argv import ArgvError

EXE = sys.executable  # an absolute path on every platform
UUID = "123e4567-e89b-42d3-a456-426614174000"


class ClaudeArgvTests(unittest.TestCase):
    def build(self, **kw):
        base = dict(model="claude-sonnet-x", effort="XHIGH")
        return argv.claude_argv(EXE, **{**base, **kw})

    def test_the_default_call_is_exactly_this(self) -> None:
        self.assertEqual(self.build(), [EXE, "-p", argv.TASK_ON_STDIN, "--output-format", "stream-json", "--verbose",
                                        "--model", "claude-sonnet-x", "--effort", "xhigh", "--permission-mode", "default",
                                        "--no-session-persistence"])

    def test_json_output_has_no_verbose_and_a_persistent_session_is_opt_in(self) -> None:
        a = self.build(output_format="json", persist_session=True)
        self.assertNotIn("--verbose", a)
        self.assertNotIn("--no-session-persistence", a)
        self.assertEqual(a[a.index("--output-format") + 1], "json")

    def test_tools_safe_mode_session_and_directories(self) -> None:
        a = self.build(allowed_tools=["Read", "Bash(git *)"], disallowed_tools=["Edit"], safe_mode=True, session_id=UUID,
                       add_dirs=[os.path.dirname(EXE)])
        self.assertEqual(a[a.index("--allowedTools") + 1], "Read,Bash(git *)")
        self.assertEqual(a[a.index("--disallowedTools") + 1], "Edit")
        self.assertIn("--safe-mode", a)
        self.assertEqual(a[a.index("--session-id") + 1], UUID)
        self.assertEqual(a[a.index("--add-dir") + 1], os.path.dirname(EXE))

    def test_only_the_canonical_uuid_form_is_passed_on_in_either_case(self) -> None:
        for s in (UUID, UUID.upper()):
            a = self.build(session_id=s)
            self.assertEqual(a[a.index("--session-id") + 1], s)

    def test_every_documented_effort_is_accepted_in_any_case(self) -> None:
        for e in ("low", "Medium", "HIGH", "xhigh", "MAX"):
            self.assertEqual(self.build(effort=e)[self.build(effort=e).index("--effort") + 1], e.lower())

    def test_undocumented_or_dangerous_values_are_refused(self) -> None:
        for kw in (dict(effort="ultra"), dict(effort=""), dict(permission_mode="bypassPermissions"), dict(permission_mode="yolo"),
                   dict(output_format="xml"), dict(model=""), dict(model="-x"), dict(model="a b"), dict(model="a;b"),
                   dict(session_id="not-a-uuid"), dict(session_id="{" + UUID + "}"), dict(session_id=UUID.replace("-", "")),
                   dict(session_id="urn:uuid:" + UUID), dict(allowed_tools=["a,b"]), dict(allowed_tools=[""]),
                   dict(add_dirs=["relative/dir"])):
            with self.assertRaises(ArgvError, msg=str(kw)):
                self.build(**kw)

    def test_the_executable_must_be_an_absolute_path(self) -> None:
        for bad in ("claude", "", "./claude"):
            with self.assertRaises(ArgvError, msg=bad):
                argv.claude_argv(bad, model="m", effort="high")

    def test_the_task_text_never_enters_the_argument_list(self) -> None:
        self.assertEqual(argv.TASK_ON_STDIN, "Follow the task given on standard input.")
        self.assertTrue(all(isinstance(x, str) for x in self.build()))


class CodexArgvTests(unittest.TestCase):
    def build(self, **kw):
        base = dict(model="gpt-x", effort="xhigh", sandbox="read-only", workdir=os.path.dirname(EXE))
        return argv.codex_exec_argv(EXE, **{**base, **kw})

    def test_the_default_call_matches_the_spec_template(self) -> None:
        self.assertEqual(self.build(), [EXE, "exec", "--json", "-m", "gpt-x", "-c", 'model_reasoning_effort="xhigh"',
                                        "--sandbox", "read-only", "-C", os.path.dirname(EXE), "--ephemeral", "-"])

    def test_optional_switches(self) -> None:
        d = os.path.dirname(EXE)
        a = self.build(sandbox="workspace-write", output_schema=EXE, last_message_file=EXE, skip_git_repo_check=True,
                       ignore_user_config=True, ephemeral=False)
        self.assertEqual(a[a.index("--sandbox") + 1], "workspace-write")
        self.assertEqual(a[a.index("--output-schema") + 1], EXE)
        self.assertEqual(a[a.index("-o") + 1], EXE)
        for flag in ("--skip-git-repo-check", "--ignore-user-config"):
            self.assertIn(flag, a)
        self.assertNotIn("--ephemeral", a)
        self.assertEqual(a[-1], "-")
        self.assertEqual(a[a.index("-C") + 1], d)

    def test_unrestricted_access_and_bad_values_are_refused(self) -> None:
        for kw in (dict(sandbox="danger-full-access"), dict(sandbox="none"), dict(effort=""), dict(effort='x"; rm'), dict(effort="X High"),
                   dict(model=""), dict(model="-m"), dict(workdir="relative"), dict(output_schema="rel.json"), dict(last_message_file="rel.txt")):
            with self.assertRaises(ArgvError, msg=str(kw)):
                self.build(**kw)

    def test_the_effort_is_whatever_the_model_advertises_in_lowercase(self) -> None:
        self.assertIn('model_reasoning_effort="minimal"', self.build(effort="Minimal"))


# Written out here from the official documentation (docs/api-references/), not taken from the module under test.
DOC_CLAUDE_BILLING = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_AWS_API_KEY", "ANTHROPIC_BASE_URL",
                      "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                      # added 2026-12-04 from the live env-vars and authentication pages
                      "ANTHROPIC_AWS_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_BEDROCK_MANTLE_BASE_URL",
                      "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_AUTH_TOKEN",
                      "ANTHROPIC_FOUNDRY_BASE_URL", "ANTHROPIC_FOUNDRY_RESOURCE", "ANTHROPIC_GOOGLE_CLOUD_BASE_URL",
                      "ANTHROPIC_IDENTITY_TOKEN_FILE", "ANTHROPIC_ORGANIZATION_ID", "ANTHROPIC_PROFILE", "ANTHROPIC_VERTEX_BASE_URL",
                      "AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                      "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD", "CLAUDE_CODE_USE_FOUNDRY",
                      "CLAUDE_CODE_USE_MANTLE",
                      # added 2026-12-04 from the live workload identity federation reference
                      "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_CONFIG_DIR"}
DOC_CLAUDE_IDENTITY = {"CLAUDE_CODE_EFFORT_LEVEL", "ANTHROPIC_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL",
                       "CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "CLAUDE_CODE_SUBAGENT_EFFORT"}
DOC_CODEX_BILLING = {"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"}


class EnvTests(unittest.TestCase):
    BASE = {"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "k", "anthropic_auth_token": "t", "ANTHROPIC_BASE_URL": "u",
            "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_EFFORT_LEVEL": "low", "ANTHROPIC_MODEL": "m",
            "CLAUDE_CODE_SUBAGENT_MODEL": "s", "OPENAI_API_KEY": "o", "CODEX_API_KEY": "c"}

    def setUp(self) -> None:
        self.base = dict(self.BASE)  # a fresh mapping per test, so no test can hide another's mutation

    def test_claude_child_env_removes_billing_routing_and_override_variables_in_any_case(self) -> None:
        r = argv.claude_child_env(self.base, client_version="2.1.334")
        for gone in ("ANTHROPIC_API_KEY", "anthropic_auth_token", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                     "CLAUDE_CODE_EFFORT_LEVEL", "ANTHROPIC_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
            self.assertNotIn(gone, r.env)
        self.assertEqual(sorted(r.removed, key=str.upper), sorted(["ANTHROPIC_API_KEY", "anthropic_auth_token", "ANTHROPIC_BASE_URL",
                                                                  "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_EFFORT_LEVEL", "ANTHROPIC_MODEL",
                                                                  "CLAUDE_CODE_SUBAGENT_MODEL"], key=str.upper))
        self.assertEqual((r.env["PATH"], r.env["HOME"]), ("/bin", "/h"))
        self.assertIn("OPENAI_API_KEY", r.env)  # not this provider's variable

    def test_every_listed_variable_is_removed_on_its_own(self) -> None:
        self.assertEqual(set(argv.CLAUDE_BILLING), DOC_CLAUDE_BILLING)
        self.assertEqual(set(argv.CLAUDE_IDENTITY), DOC_CLAUDE_IDENTITY)
        self.assertEqual(set(argv.CODEX_BILLING), DOC_CODEX_BILLING)
        for name in sorted(DOC_CLAUDE_BILLING | DOC_CLAUDE_IDENTITY):
            r = argv.claude_child_env({name: "x", "KEEP": "1"}, client_version="2.1.334")
            self.assertNotIn(name, r.env, name)
            self.assertEqual((r.removed, r.env["KEEP"]), ((name,), "1"), name)
        for name in sorted(DOC_CODEX_BILLING):
            r = argv.codex_child_env({name.lower(): "x", "KEEP": "1"})
            self.assertEqual((r.removed, r.env), ((name.lower(),), {"KEEP": "1"}), name)
        self.assertEqual(argv.billing_hazards({n: "x" for n in DOC_CLAUDE_BILLING | DOC_CODEX_BILLING}),
                         sorted(DOC_CLAUDE_BILLING | DOC_CODEX_BILLING))

    def test_the_input_mapping_is_not_changed(self) -> None:
        base = dict(self.base)  # a fresh copy, so an earlier test cannot hide a mutation
        before = dict(base)
        argv.claude_child_env(base, client_version="2.1.334")
        argv.codex_child_env(base)
        self.assertEqual(base, before)

    def test_the_concurrency_safeguards_are_set_only_for_a_supporting_client(self) -> None:
        for v in ("2.1.217", "2.1.334", "2.1.334 (Claude Code)", "3.0.0"):
            e = argv.claude_child_env({}, client_version=v).env
            self.assertEqual((e["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"], e["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"]), ("12", "2"), v)
        for v in ("2.1.216", "1.9.999", "garbage", None, ""):
            r = argv.claude_child_env({}, client_version=v)
            self.assertNotIn("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", r.env, v)
            self.assertTrue(any("concurrency" in n for n in r.notes), v)

    def test_the_parent_environment_is_checked_for_billing_and_identity_hazards(self) -> None:
        self.assertEqual(argv.billing_hazards(self.base), sorted(["ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
                                                                  "CODEX_API_KEY", "OPENAI_API_KEY", "anthropic_auth_token"]))
        self.assertEqual(argv.identity_overrides(self.base), ["ANTHROPIC_MODEL", "CLAUDE_CODE_EFFORT_LEVEL", "CLAUDE_CODE_SUBAGENT_MODEL"])
        self.assertEqual(argv.billing_hazards({"PATH": "/bin", "HOME": "/h"}), [])
        self.assertEqual(argv.identity_overrides({"PATH": "/bin"}), [])

    def test_codex_child_env_removes_api_keys(self) -> None:
        r = argv.codex_child_env(self.base)
        self.assertNotIn("OPENAI_API_KEY", r.env)
        self.assertNotIn("CODEX_API_KEY", r.env)
        self.assertEqual(sorted(r.removed), ["CODEX_API_KEY", "OPENAI_API_KEY"])
        self.assertIn("ANTHROPIC_API_KEY", r.env)


if __name__ == "__main__":
    unittest.main()
