# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading the auth mode of each provider CLI: HIVESOS.md section 4.2 items 2 and 5, and runtime eval RT-27.

The sources are the records claude-code-auth-status, claude-code-authentication, claude-code-api-key-helper,
claude-code-settings-files, codex-login-status, codex-auth-credentials and codex-config-routing-keys. The wording of
`codex login status` is an observation of one client, so every other wording must read as blocked.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hivesos import argv, auth, proctree
from hivesos.proctree import ProcError, Termination

EMAIL = "someone@example.test"
SECRET = "dummy-credential-0123456789"
CLAUDE = str(Path(sys.executable).resolve())  # any absolute path: the runner is a fake in most tests
CODEX = CLAUDE


class Run:
    """A fake runner: returns a fixed result (or raises) and records every call."""

    def __init__(self, rc=0, out="", err="", raises: BaseException | None = None) -> None:  # type: ignore[no-untyped-def]
        self.result, self.raises, self.calls = (rc, out, err), raises, []

    def __call__(self, args, env, timeout):  # type: ignore[no-untyped-def]
        self.calls.append((list(args), dict(env), timeout))
        if self.raises is not None:
            raise self.raises
        return self.result


def status(method: str, **extra) -> str:  # type: ignore[no-untyped-def]
    return json.dumps({"loggedIn": method != "none", "authMethod": method, "email": EMAIL, "orgName": "Some Org", **extra})


def both(claude: Run, codex: Run):  # type: ignore[no-untyped-def]
    """One runner for both clients, as in production: `auth status` goes to the Claude fake, `login status` to the Codex one."""
    return lambda args, env, timeout: (claude if args[1] == "auth" else codex)(args, env, timeout)


class Files(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.project = Path(tmp.name) / "project"
        self.home.mkdir()
        self.project.mkdir()

    def put(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def settings(self, where: str, data) -> None:  # type: ignore[no-untyped-def]
        base = {"user": self.home / ".claude" / "settings.json", "project": self.project / ".claude" / "settings.json",
                "local": self.project / ".claude" / "settings.local.json"}[where]
        self.put(base, data if isinstance(data, str) else json.dumps(data))

    def scan(self, env=None, *, project_dir="default", windows=False):  # type: ignore[no-untyped-def]
        return auth.claude_config_blockers(env or {}, home=self.home, project_dir=self.project if project_dir == "default" else project_dir, windows=windows)


class ClaudeModeTests(unittest.TestCase):
    def read(self, run: Run, **kw):  # type: ignore[no-untyped-def]
        with tempfile.TemporaryDirectory() as tmp:
            return auth.read_claude(CLAUDE, env=kw.pop("env", {"PATH": "p"}), home=tmp, project_dir=None, run=run)

    def test_the_subscription_login_is_the_only_accepted_mode(self) -> None:
        r = self.read(Run(0, status("claude.ai")))
        self.assertEqual((r.provider, r.mode, r.blockers, r.ok), ("claude-code", "claude.ai", (), True))

    def test_every_other_documented_mode_blocks_and_is_named(self) -> None:
        for method, rc in (("none", 1), ("oauth_token", 0), ("api_key", 0), ("api_key_helper", 0), ("third_party", 0)):
            r = self.read(Run(rc, status(method)))
            self.assertEqual((r.mode, r.blockers, r.ok), (method, (f"auth-mode:claude-code:{method}",), False), method)

    def test_anything_that_cannot_be_read_blocks_as_unreadable(self) -> None:
        cases = {"not json": Run(0, "Logged in"), "list document": Run(0, "[]"), "no field": Run(0, json.dumps({"loggedIn": True})),
                 "not text": Run(0, json.dumps({"authMethod": 5})), "a list": Run(0, json.dumps({"authMethod": ["claude.ai"]})), "unknown value": Run(0, status("future_mode")),
                 "empty": Run(0, ""), "timeout": Run(None, "", ""), "crash": Run(2, status("claude.ai")),
                 "contradiction": Run(1, status("claude.ai")), "runner error": Run(raises=ProcError("cannot start")),
                 "os error": Run(raises=OSError("gone"))}
        for name, run in cases.items():
            r = self.read(run)
            self.assertEqual((r.mode, r.blockers, r.ok), ("unreadable", ("auth-mode:claude-code:unreadable",), False), name)

    def test_nothing_the_client_prints_is_kept_or_named(self) -> None:
        for out in (status("claude.ai"), status(SECRET), status("api_key", token=SECRET), f"{EMAIL} {SECRET}"):
            r = self.read(Run(0, out, f"stderr {SECRET}"))
            for text in (repr(r), r.mode, " ".join(r.blockers)):
                self.assertNotIn(SECRET, text)
                self.assertNotIn(EMAIL, text)
                self.assertNotIn("Some Org", text)

    def test_the_call_is_the_documented_one_under_a_stripped_environment(self) -> None:
        run = Run(0, status("claude.ai"))
        parent = {"PATH": "p", "HOME": "h", "ANTHROPIC_API_KEY": SECRET, "claude_code_oauth_token": SECRET, "CLAUDE_CODE_USE_FOUNDRY": "1", "OPENAI_API_KEY": SECRET}
        before = dict(parent)
        self.read(run, env=parent)
        [(args, env, timeout)] = run.calls
        self.assertEqual(args, [CLAUDE, "auth", "status"])
        self.assertEqual(env, {"PATH": "p", "HOME": "h"})  # every provider's credential variables are gone, not only this one's
        self.assertEqual((parent, 0 < timeout <= 60), (before, True))


class CodexModeTests(unittest.TestCase):
    def read(self, run: Run, env=None):  # type: ignore[no-untyped-def]
        with tempfile.TemporaryDirectory() as tmp:
            return auth.read_codex(CODEX, env=env or {"PATH": "p"}, home=tmp, run=run)

    def test_the_observed_chatgpt_line_is_the_only_accepted_mode(self) -> None:
        for out, err in (("", "Logged in using ChatGPT\n"), ("Logged in using ChatGPT\n", ""), ("\n", "  Logged in using ChatGPT  \r\n\n")):
            r = self.read(Run(0, out, err))
            self.assertEqual((r.provider, r.mode, r.blockers, r.ok), ("codex", "chatgpt", (), True), (out, err))

    def test_every_other_wording_blocks_as_unrecognised(self) -> None:
        for out, err in (("", "Logged in using an API key - sk-abc***XYZ\n"), ("", "Logged in using ChatGPT\nLogged in using ChatGPT\n"),
                         ("", "Logged in using ChatGPT (workload identity)\n"), ("", "logged in using chatgpt\n"), ("", ""),
                         ("Logged in using ChatGPT\n", "warning: something else\n"), ("", "Not logged in\n")):
            r = self.read(Run(0, out, err))
            self.assertEqual((r.mode, r.blockers, r.ok), ("unrecognised", ("auth-mode:codex:unrecognised",), False), (out, err))

    def test_a_failed_or_missing_run_blocks_as_unreadable_even_with_the_right_line(self) -> None:
        for run in (Run(1, "", "Logged in using ChatGPT\n"), Run(None, "", ""), Run(raises=ProcError("cannot start")), Run(raises=OSError("gone"))):
            r = self.read(run)
            self.assertEqual((r.mode, r.blockers), ("unreadable", ("auth-mode:codex:unreadable",)))

    def test_nothing_the_client_prints_is_kept_or_named(self) -> None:
        r = self.read(Run(0, "", f"Logged in using an API key - {SECRET}\n"))
        for text in (repr(r), r.mode, " ".join(r.blockers)):
            self.assertNotIn(SECRET, text)

    def test_the_call_is_the_documented_one_under_a_stripped_environment(self) -> None:
        run = Run(0, "", "Logged in using ChatGPT\n")
        parent = {"PATH": "p", "OPENAI_API_KEY": SECRET, "codex_access_token": SECRET, "ANTHROPIC_API_KEY": SECRET}
        self.read(run, env=parent)
        [(args, env, _)] = run.calls
        self.assertEqual(args, [CODEX, "login", "status"])
        self.assertEqual(env, {"PATH": "p"})  # every provider's credential variables are gone, not only this one's


class ClaudeConfigTests(Files):
    def test_no_settings_and_no_profile_means_no_blockers(self) -> None:
        self.assertEqual(self.scan(), ())
        self.settings("user", {"theme": "dark", "env": {"DISABLE_AUTO_COMPACT": "1", "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "50"}})
        self.assertEqual(self.scan(), ())

    def test_an_api_key_helper_in_any_settings_file_is_named(self) -> None:
        for where in ("user", "project", "local"):
            self.settings(where, {"apiKeyHelper": f"/bin/get-key {SECRET}"})
            self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",), where)
            (self.home / ".claude" / "settings.json").unlink(missing_ok=True)
            (self.project / ".claude" / "settings.json").unlink(missing_ok=True)
            (self.project / ".claude" / "settings.local.json").unlink(missing_ok=True)
        self.settings("user", {"apiKeyHelper": ""})
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",))  # present at all counts: an empty value is not documented as unset

    def test_a_credential_or_routing_variable_set_in_env_is_named_in_canonical_case(self) -> None:
        self.settings("project", {"env": {"anthropic_base_url": "https://proxy.test", "ANTHROPIC_API_KEY": SECRET,
                                          "CLAUDE_CODE_USE_BEDROCK": "1", "DISABLE_AUTO_COMPACT": "1"}})
        self.assertEqual(self.scan(), ("auth-config:claude-code:env:ANTHROPIC_API_KEY", "auth-config:claude-code:env:ANTHROPIC_BASE_URL",
                                       "auth-config:claude-code:env:CLAUDE_CODE_USE_BEDROCK"))

    def test_an_empty_string_cancels_a_variable_and_so_does_not_count(self) -> None:
        self.settings("user", {"env": {"ANTHROPIC_BASE_URL": "", "ANTHROPIC_API_KEY": ""}})
        self.assertEqual(self.scan(), ())
        self.settings("user", {"env": {"CLAUDE_CODE_USE_BEDROCK": 1}})  # a non-string value is not documented, so it counts
        self.assertEqual(self.scan(), ("auth-config:claude-code:env:CLAUDE_CODE_USE_BEDROCK",))

    def test_unreadable_settings_block_and_leak_nothing(self) -> None:
        for data in ("{not json " + SECRET, "[]", json.dumps({"env": [SECRET]}), json.dumps({"env": SECRET})):
            self.settings("user", data)
            self.assertEqual(self.scan(), ("auth-config:claude-code:unreadable-settings",), data[:12])
        (self.home / ".claude" / "settings.json").unlink()
        (self.home / ".claude" / "settings.json").mkdir()  # a directory where the file should be
        self.assertEqual(self.scan(), ("auth-config:claude-code:unreadable-settings",))

    def test_each_blocker_is_reported_once_and_in_sorted_order(self) -> None:
        self.settings("user", {"apiKeyHelper": "x", "env": {"ANTHROPIC_API_KEY": "k"}})
        self.settings("local", {"apiKeyHelper": "y", "env": {"ANTHROPIC_API_KEY": "k", "ANTHROPIC_AUTH_TOKEN": "t"}})
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper", "auth-config:claude-code:env:ANTHROPIC_API_KEY",
                                       "auth-config:claude-code:env:ANTHROPIC_AUTH_TOKEN"))

    def test_the_user_file_comes_from_the_config_directory_when_it_is_set(self) -> None:
        elsewhere = self.home / "elsewhere"
        self.put(elsewhere / "settings.json", json.dumps({"apiKeyHelper": "x"}))
        self.assertEqual(self.scan(), ())  # not set: the default ~/.claude holds nothing
        self.assertEqual(self.scan({"CLAUDE_CONFIG_DIR": str(elsewhere)}), ("auth-config:claude-code:apiKeyHelper",))
        self.settings("user", {"apiKeyHelper": "x"})
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",))
        (elsewhere / "settings.json").unlink()
        self.assertEqual(self.scan({"CLAUDE_CONFIG_DIR": str(elsewhere)}), ())  # set: the default location is ignored

    def test_project_files_are_read_only_when_a_project_directory_is_given(self) -> None:
        self.settings("project", {"apiKeyHelper": "x"})
        self.assertEqual(self.scan(project_dir=None), ())
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",))

    def test_environment_names_are_matched_ignoring_case_and_an_empty_value_means_unset(self) -> None:
        elsewhere = self.home / "elsewhere"
        self.put(elsewhere / "settings.json", json.dumps({"apiKeyHelper": "x"}))
        self.assertEqual(self.scan({"claude_config_dir": str(elsewhere)}), ("auth-config:claude-code:apiKeyHelper",))
        self.assertEqual(self.scan({"CLAUDE_CONFIG_DIR": ""}), ())  # empty: the default location, which holds nothing
        self.put(self.home / "AppData" / "Anthropic" / "active_config", "x")
        self.assertEqual(self.scan({"appdata": str(self.home / "AppData")}, windows=True), ("auth-config:claude-code:anthropic-profile",))
        self.assertEqual(self.scan({"APPDATA": ""}, windows=True), ())

    def test_an_empty_or_non_text_value_never_hides_a_real_one_or_crashes(self) -> None:
        elsewhere = self.home / "elsewhere"
        self.put(elsewhere / "settings.json", json.dumps({"apiKeyHelper": "x"}))
        self.assertEqual(self.scan({"claude_config_dir": "", "CLAUDE_CONFIG_DIR": str(elsewhere)}), ("auth-config:claude-code:apiKeyHelper",))
        self.assertEqual(self.scan({"CLAUDE_CONFIG_DIR": 5, "PATH": None}), ())  # type: ignore[dict-item]

    def test_an_unset_appdata_never_falls_back_to_the_working_directory(self) -> None:
        stray = self.home / "cwd"
        self.put(stray / "Anthropic" / "active_config", "x")
        before = os.getcwd()
        os.chdir(stray)
        self.addCleanup(os.chdir, before)
        self.assertEqual(self.scan({}, windows=True), ())

    def test_a_byte_order_mark_does_not_make_a_settings_file_unreadable(self) -> None:
        path = self.home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"apiKeyHelper": "x"}).encode("utf-8"))
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",))

    def test_a_null_env_block_is_an_absent_one(self) -> None:
        self.settings("user", {"env": None})
        self.assertEqual(self.scan(), ())

    def test_a_profile_directory_that_cannot_be_listed_reads_as_a_saved_profile(self) -> None:
        d = self.home / ".config" / "anthropic"
        self.put(d / "configs", "a file where the directory should be")
        self.assertEqual(self.scan(), ("auth-config:claude-code:anthropic-profile",))

    def test_a_saved_profile_blocks_because_it_can_take_over_when_the_login_expires(self) -> None:
        d = self.home / ".config" / "anthropic"
        self.assertEqual(self.scan(), ())
        d.mkdir(parents=True)
        (d / "configs").mkdir()
        self.assertEqual(self.scan(), ())  # an empty directory holds no profile
        self.put(d / "configs" / "work.json", SECRET)
        self.assertEqual(self.scan(), ("auth-config:claude-code:anthropic-profile",))
        (d / "configs" / "work.json").unlink()
        self.put(d / "active_config", "work")
        self.assertEqual(self.scan(), ("auth-config:claude-code:anthropic-profile",))

    def test_the_profile_directory_is_per_platform_and_its_files_are_never_opened(self) -> None:
        appdata = self.home / "AppData"
        self.put(appdata / "Anthropic" / "configs" / "work.json", SECRET)
        self.assertEqual(self.scan({"APPDATA": str(appdata)}, windows=False), ())  # POSIX looks under ~/.config/anthropic
        self.assertEqual(self.scan({"APPDATA": str(appdata)}, windows=True), ("auth-config:claude-code:anthropic-profile",))
        self.assertEqual(self.scan({}, windows=True), ())  # no APPDATA: there is no known directory to look in
        self.put(self.home / ".config" / "anthropic" / "active_config", "x")
        self.assertEqual(self.scan({}, windows=True), ())  # Windows does not look under ~/.config
        real = open
        opened: list[str] = []

        def spy(file, *a, **k):  # type: ignore[no-untyped-def]
            opened.append(str(file))
            return real(file, *a, **k)

        with mock.patch("builtins.open", spy), mock.patch.object(Path, "open", lambda self, *a, **k: opened.append(str(self)) or real(self, *a, **k)):
            self.scan({"APPDATA": str(appdata)}, windows=True)
        self.assertEqual([p for p in opened if "configs" in p or "active_config" in p], [])


class ClaudeManagedTests(Files):
    """Managed settings, their drop-in directory and the server-managed cache outrank every other file (docs/api-references/claude-code-managed-settings.json)."""

    def managed(self, name: str, data) -> None:  # type: ignore[no-untyped-def]
        self.put(self.home.parent / "managed" / name, data if isinstance(data, str) else json.dumps(data))

    def scan(self, env=None, *, project_dir="default", windows=False):  # type: ignore[no-untyped-def]
        return auth.claude_config_blockers(env or {}, home=self.home, project_dir=self.project if project_dir == "default" else project_dir,
                                           windows=windows, managed_dir=self.home.parent / "managed")

    def test_a_key_helper_or_a_routing_variable_in_managed_settings_is_named(self) -> None:
        self.managed("managed-settings.json", {"apiKeyHelper": "x"})
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper",))
        self.managed("managed-settings.json", {"env": {"ANTHROPIC_BASE_URL": "https://proxy.test"}})
        self.assertEqual(self.scan(), ("auth-config:claude-code:env:ANTHROPIC_BASE_URL",))

    def test_every_json_drop_in_is_read_and_nothing_else_there(self) -> None:
        self.managed("managed-settings.d/10-a.json", {"env": {"ANTHROPIC_API_KEY": "x"}})
        self.managed("managed-settings.d/20-b.json", {"apiKeyHelper": "x"})
        self.managed("managed-settings.d/notes.txt", "not json {")
        self.assertEqual(self.scan(), ("auth-config:claude-code:apiKeyHelper", "auth-config:claude-code:env:ANTHROPIC_API_KEY"))

    def test_an_unreadable_managed_file_or_drop_in_directory_blocks(self) -> None:
        self.managed("managed-settings.json", "{not json")
        self.assertEqual(self.scan(), ("auth-config:claude-code:unreadable-settings",))
        (self.home.parent / "managed" / "managed-settings.json").unlink()
        self.managed("managed-settings.d", "a file where the directory should be")
        self.assertEqual(self.scan(), ("auth-config:claude-code:unreadable-settings",))

    def test_the_server_managed_cache_in_the_config_directory_is_read(self) -> None:
        self.put(self.home / ".claude" / "remote-settings.json", json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": SECRET}}))
        self.assertEqual(self.scan(), ("auth-config:claude-code:env:ANTHROPIC_AUTH_TOKEN",))
        moved = self.home.parent / "cfg"
        self.put(moved / "remote-settings.json", json.dumps({"apiKeyHelper": "x"}))
        self.assertEqual(self.scan({"CLAUDE_CONFIG_DIR": str(moved)}), ("auth-config:claude-code:apiKeyHelper",))

    def test_no_managed_files_mean_no_blockers(self) -> None:
        self.assertEqual(self.scan(), ())

    def test_the_default_managed_directory_is_the_documented_one_per_platform(self) -> None:
        with mock.patch("hivesos.auth.sys.platform", "darwin"):
            self.assertEqual(auth.claude_managed_dir(windows=False), Path("/Library/Application Support/ClaudeCode"))
        with mock.patch("hivesos.auth.sys.platform", "linux"):
            self.assertEqual(auth.claude_managed_dir(windows=False), Path("/etc/claude-code"))
        self.assertEqual(str(auth.claude_managed_dir(windows=True)).replace("/", "\\"), "C:\\Program Files\\ClaudeCode")

    def test_the_profile_directory_moves_with_anthropic_config_dir(self) -> None:
        moved = self.home.parent / "anthropic-moved"
        self.put(moved / "configs" / "work.json", "{}")
        self.assertEqual(self.scan({"ANTHROPIC_CONFIG_DIR": str(moved)}), ("auth-config:claude-code:anthropic-profile",))
        self.assertEqual(self.scan({"ANTHROPIC_CONFIG_DIR": str(self.home.parent / "empty")}), ())
        self.put(self.home / ".config" / "anthropic" / "active_config", "x")
        self.assertEqual(self.scan({"ANTHROPIC_CONFIG_DIR": str(self.home.parent / "empty")}), ())  # the default is not used when the variable is set
        self.assertEqual(self.scan({"ANTHROPIC_CONFIG_DIR": str(moved)}, windows=True), ("auth-config:claude-code:anthropic-profile",))

    def test_the_profile_variables_in_a_settings_env_block_are_named(self) -> None:
        self.settings("user", {"env": {"ANTHROPIC_CONFIG_DIR": "/x", "ANTHROPIC_IDENTITY_TOKEN": SECRET}})
        got = self.scan()
        self.assertEqual(got, ("auth-config:claude-code:env:ANTHROPIC_CONFIG_DIR", "auth-config:claude-code:env:ANTHROPIC_IDENTITY_TOKEN"))
        self.assertNotIn(SECRET, repr(got))


class CodexManagedTests(Files):
    """The system config, legacy managed defaults and requirements (docs/api-references/codex-managed-configuration.json)."""

    def system(self, name: str, text: str) -> None:
        self.put(self.home.parent / "etc-codex" / name, text)

    def scan(self, env=None, *, windows=False):  # type: ignore[no-untyped-def]
        return auth.codex_config_blockers(env or {}, home=self.home, windows=windows, system_dir=self.home.parent / "etc-codex")

    def test_the_system_config_and_managed_defaults_are_checked_like_the_user_config(self) -> None:
        for name in ("config.toml", "managed_config.toml"):
            with self.subTest(name):
                self.system(name, 'openai_base_url = "https://proxy.test"')
                self.assertEqual(self.scan(), ("auth-config:codex:openai_base_url",))
                (self.home.parent / "etc-codex" / name).unlink()
        self.assertEqual(self.scan(), ())

    def test_requirements_that_route_or_shut_out_the_subscription_login_are_named(self) -> None:
        for text, want in (('chatgpt_base_url = "https://proxy.test"', ("auth-config:codex:chatgpt_base_url",)),
                           ('allowed_login_methods = ["api"]', ("auth-config:codex:allowed_login_methods",)),
                           ('allowed_login_methods = "chatgpt"', ("auth-config:codex:allowed_login_methods",)),
                           ('allowed_login_methods = ["chatgpt"]', ()), ('allowed_login_methods = ["chatgpt", "api"]', ()),
                           ('allowed_chatgpt_workspaces = ["w"]', ())):
            with self.subTest(text):
                self.system("requirements.toml", text)
                self.assertEqual(self.scan(), want)

    def test_unreadable_managed_layers_block(self) -> None:
        for name in ("config.toml", "managed_config.toml", "requirements.toml"):
            with self.subTest(name):
                self.system(name, "not = [toml")
                self.assertEqual(self.scan(), ("auth-config:codex:unreadable-config",))
                (self.home.parent / "etc-codex" / name).unlink()

    def test_on_windows_the_managed_defaults_sit_in_the_home_codex_folder_and_requirements_under_programdata(self) -> None:
        self.system("config.toml", 'openai_base_url = "u"')  # the system config is Unix only
        self.assertEqual(self.scan(windows=True), ())  # no PROGRAMDATA: the requirements file cannot be located and is skipped
        data = self.home.parent / "programdata"
        self.assertEqual(self.scan({"PROGRAMDATA": str(data)}, windows=True), ())
        self.put(data / "OpenAI" / "Codex" / "requirements.toml", 'chatgpt_base_url = "u"')
        self.put(self.home / ".codex" / "managed_config.toml", 'model_provider = "custom"')
        self.assertEqual(auth.codex_config_blockers({"PROGRAMDATA": str(data)}, home=self.home, windows=True),
                         ("auth-config:codex:chatgpt_base_url", "auth-config:codex:model_provider"))

    def test_the_default_system_directory_is_etc_codex(self) -> None:
        self.assertEqual(auth.CODEX_SYSTEM_DIR, Path("/etc/codex"))


class CodexConfigTests(Files):
    def config(self, text: str) -> None:
        self.put(self.home / ".codex" / "config.toml", text)

    def scan(self, env=None):  # type: ignore[no-untyped-def]
        return auth.codex_config_blockers(env or {}, home=self.home)

    def test_no_file_and_an_ordinary_config_mean_no_blockers(self) -> None:
        self.assertEqual(self.scan(), ())
        self.config('model = "m"\nmodel_provider = "openai"\nforced_login_method = "chatgpt"\n[mcp_servers.x]\ncommand = "y"\n[features]\napps = true\n')
        self.assertEqual(self.scan(), ())

    def test_a_custom_provider_or_endpoint_or_api_login_is_named(self) -> None:
        for text, name in (('model_provider = "custom"', "model_provider"), ('openai_base_url = "https://proxy.test"', "openai_base_url"),
                           ('chatgpt_base_url = "https://proxy.test"', "chatgpt_base_url"), ('forced_login_method = "api"', "forced_login_method"),
                           ('forced_login_method = "other"', "forced_login_method"), ('profile = "work"', "profile"), ("[profiles.work]\nmodel = 'm'", "profile"), ("[profiles]", "profile")):
            self.config(text)
            self.assertEqual(self.scan(), (f"auth-config:codex:{name}",), text)

    def test_a_provider_table_that_nothing_selects_does_not_block(self) -> None:
        self.config('[model_providers.custom]\nbase_url = "https://proxy.test"\nenv_key = "SOME_KEY"\n')
        self.assertEqual(self.scan(), ())

    def test_blockers_are_sorted_and_carry_no_values(self) -> None:
        self.config(f'openai_base_url = "https://{SECRET}.test"\nmodel_provider = "{SECRET}"\nprofile = "{SECRET}"\n')
        r = self.scan()
        self.assertEqual(r, ("auth-config:codex:model_provider", "auth-config:codex:openai_base_url", "auth-config:codex:profile"))
        self.assertNotIn(SECRET, " ".join(r))

    def test_a_config_that_cannot_be_read_blocks_and_leaks_nothing(self) -> None:
        self.config(f'model_provider = "{SECRET}\n[broken')
        self.assertEqual(self.scan(), ("auth-config:codex:unreadable-config",))
        (self.home / ".codex" / "config.toml").unlink()
        (self.home / ".codex" / "config.toml").mkdir()
        self.assertEqual(self.scan(), ("auth-config:codex:unreadable-config",))
        (self.home / ".codex" / "config.toml").rmdir()
        (self.home / ".codex" / "config.toml").write_bytes(b"\xff\xfe\x00")  # not valid UTF-8
        self.assertEqual(self.scan(), ("auth-config:codex:unreadable-config",))

    def test_the_config_comes_from_codex_home_when_it_is_set(self) -> None:
        elsewhere = self.home / "elsewhere"
        self.put(elsewhere / "config.toml", 'model_provider = "custom"')
        self.assertEqual(self.scan(), ())
        self.assertEqual(self.scan({"CODEX_HOME": str(elsewhere)}), ("auth-config:codex:model_provider",))
        self.config('model_provider = "custom"')
        (elsewhere / "config.toml").unlink()
        self.assertEqual(self.scan({"CODEX_HOME": str(elsewhere)}), ())

    def test_the_secret_credential_file_is_never_opened(self) -> None:
        self.put(self.home / ".codex" / "auth.json", SECRET)
        self.config('model = "m"')
        real = open
        opened: list[str] = []

        def spy(file, *a, **k):  # type: ignore[no-untyped-def]
            opened.append(str(file))
            return real(file, *a, **k)

        with mock.patch("builtins.open", spy), mock.patch.object(Path, "open", lambda self, *a, **k: opened.append(str(self)) or real(self, *a, **k)):
            self.scan()
            auth.read_codex(CODEX, env={}, home=self.home, run=Run(0, "", "Logged in using ChatGPT\n"))
        self.assertEqual([p for p in opened if "auth.json" in p], [])
        self.assertTrue(any(p.endswith("config.toml") for p in opened))


class ReadTests(Files):
    def test_a_good_mode_with_a_bad_setting_is_still_blocked_and_keeps_the_observed_mode(self) -> None:
        self.settings("user", {"apiKeyHelper": "x"})
        r = auth.read_claude(CLAUDE, env={}, home=self.home, project_dir=self.project, run=Run(0, status("claude.ai")))
        self.assertEqual((r.mode, r.blockers, r.ok), ("claude.ai", ("auth-config:claude-code:apiKeyHelper",), False))

    def test_a_bad_mode_is_listed_before_the_settings_findings(self) -> None:
        self.settings("user", {"apiKeyHelper": "x"})
        r = auth.read_claude(CLAUDE, env={}, home=self.home, project_dir=self.project, run=Run(0, status("api_key")))
        self.assertEqual(r.blockers, ("auth-mode:claude-code:api_key", "auth-config:claude-code:apiKeyHelper"))
        self.put(self.home / ".codex" / "config.toml", 'openai_base_url = "u"')
        c = auth.read_codex(CODEX, env={}, home=self.home, run=Run(0, "", "Logged in using an API key\n"))
        self.assertEqual(c.blockers, ("auth-mode:codex:unrecognised", "auth-config:codex:openai_base_url"))

    def test_the_project_directory_and_the_platform_reach_the_settings_scan(self) -> None:
        self.settings("project", {"apiKeyHelper": "x"})
        r = auth.read_claude(CLAUDE, env={}, home=self.home, project_dir=self.project, run=Run(0, status("claude.ai")))
        self.assertEqual(r.blockers, ("auth-config:claude-code:apiKeyHelper",))
        self.assertTrue(auth.read_claude(CLAUDE, env={}, home=self.home, run=Run(0, status("claude.ai"))).ok)  # no project directory, no project file
        self.put(self.home / ".config" / "anthropic" / "active_config", "x")
        run = Run(0, status("claude.ai"))
        self.assertEqual(auth.read_claude(CLAUDE, env={}, home=self.home, run=run, windows=False).blockers, ("auth-config:claude-code:anthropic-profile",))
        self.assertEqual(auth.read_claude(CLAUDE, env={}, home=self.home, run=run, windows=True).blockers, ())  # Windows looks under APPDATA only

    def test_a_clean_machine_reads_as_ok_for_both_providers(self) -> None:
        self.assertTrue(auth.read_claude(CLAUDE, env={}, home=self.home, project_dir=self.project, run=Run(0, status("claude.ai"))).ok)
        self.assertTrue(auth.read_codex(CODEX, env={}, home=self.home, run=Run(0, "", "Logged in using ChatGPT\n")).ok)


class SessionReaderTests(Files):
    """The reader the broker is given (plan item H2): a clean reading is kept 60 s, a blocked one is never kept (owner decision on audit escalation M-11)."""

    def reader(self, claude_run=None, codex_run=None, **kw):  # type: ignore[no-untyped-def]
        self.claude_run = claude_run or Run(0, status("claude.ai"))
        self.codex_run = codex_run or Run(0, "", "Logged in using ChatGPT\n")
        kw.setdefault("claude", CLAUDE)
        kw.setdefault("codex", CODEX)
        return auth.session_reader(env={"PATH": "p"}, home=self.home, project_dir=self.project, run=both(self.claude_run, self.codex_run), **kw)

    def test_each_provider_is_read_by_its_own_reader(self) -> None:
        read = self.reader()
        self.assertEqual((read("claude-code").mode, read("claude-code").ok), ("claude.ai", True))
        self.assertEqual((read("codex").mode, read("codex").ok), ("chatgpt", True))
        self.assertEqual([c[0][1:] for c in self.claude_run.calls], [["auth", "status"]])
        self.assertEqual([c[0][1:] for c in self.codex_run.calls], [["login", "status"]])

    def test_a_clean_reading_is_kept_for_its_time_to_live_and_then_read_again(self) -> None:
        now = [100.0]
        read = self.reader(clock=lambda: now[0])
        for _ in range(5):
            self.assertTrue(read("claude-code").ok)
        self.assertEqual(len(self.claude_run.calls), 1)
        self.assertEqual(len(self.codex_run.calls), 0)  # a provider nobody launches is never read
        now[0] += 59.9
        read("claude-code")
        self.assertEqual(len(self.claude_run.calls), 1)
        now[0] += 0.2  # 60.1 s after the read: the owner's limit of 60 s (audit escalation M-11)
        read("claude-code")
        self.assertEqual(len(self.claude_run.calls), 2)

    def test_a_blocked_reading_is_never_kept(self) -> None:
        read = self.reader(claude_run=Run(0, status("api_key")), clock=lambda: 0.0)
        for _ in range(3):
            self.assertEqual(read("claude-code").blockers, ("auth-mode:claude-code:api_key",))
        self.assertEqual(len(self.claude_run.calls), 3)

    def test_a_setting_added_during_the_session_is_seen_once_the_reading_expires(self) -> None:
        now = [0.0]
        read = self.reader(clock=lambda: now[0])
        self.assertTrue(read("claude-code").ok)
        self.settings("user", {"apiKeyHelper": "x"})
        now[0] += 61
        self.assertEqual(read("claude-code").blockers, ("auth-config:claude-code:apiKeyHelper",))

    def test_forget_makes_the_next_launch_read_again(self) -> None:
        read = self.reader(clock=lambda: 0.0)
        read("claude-code")
        read.forget("claude-code")  # type: ignore[attr-defined]
        read.forget("codex")  # type: ignore[attr-defined]  # forgetting what was never read is harmless
        read("claude-code")
        self.assertEqual(len(self.claude_run.calls), 2)

    def test_a_new_session_reads_again(self) -> None:
        self.assertFalse(self.reader(claude_run=Run(0, status("api_key")))("claude-code").ok)
        self.assertTrue(self.reader(claude_run=Run(0, status("claude.ai")))("claude-code").ok)

    def test_a_missing_client_or_an_unknown_provider_reads_as_unreadable_and_runs_nothing(self) -> None:
        read = self.reader(claude=None, codex=None)
        self.assertEqual(read("claude-code"), auth.AuthReading("claude-code", "unreadable", ("auth-mode:claude-code:unreadable",)))
        self.assertEqual(read("codex"), auth.AuthReading("codex", "unreadable", ("auth-mode:codex:unreadable",)))
        self.assertEqual(read("fake").blockers, ("auth-mode:fake:unreadable",))
        self.assertEqual((self.claude_run.calls, self.codex_run.calls), ([], []))

    def test_a_reader_that_raises_is_not_cached(self) -> None:
        read = self.reader()
        with mock.patch.object(auth, "read_claude", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                read("claude-code")
        self.assertTrue(read("claude-code").ok)  # the broker turns the raise into unreadable; the next launch tries again
        self.assertEqual(len(self.claude_run.calls), 1)

    def test_the_parent_env_home_project_and_platform_reach_the_readings(self) -> None:
        self.settings("project", {"apiKeyHelper": "x"})
        self.put(self.home / ".codex" / "config.toml", 'openai_base_url = "u"')
        read = self.reader(windows=False)
        self.assertEqual(read("claude-code").blockers, ("auth-config:claude-code:apiKeyHelper",))
        self.assertEqual(read("codex").blockers, ("auth-config:codex:openai_base_url",))
        self.put(self.home / ".config" / "anthropic" / "active_config", "x")
        self.assertEqual(self.reader(windows=True)("claude-code").blockers, ("auth-config:claude-code:apiKeyHelper",))  # Windows looks under APPDATA only
        self.assertEqual(self.reader(windows=False)("claude-code").blockers, ("auth-config:claude-code:anthropic-profile", "auth-config:claude-code:apiKeyHelper"))
        auth.session_reader(env={"PATH": "p", "ANTHROPIC_API_KEY": SECRET}, home=self.home, claude=CLAUDE, codex=None, run=both(self.claude_run, self.codex_run))("claude-code")
        self.assertEqual(self.claude_run.calls[-1][1], {"PATH": "p"})  # the status command never sees the key

    def test_it_feeds_the_broker_blocked_in_one_session_and_started_in_the_next(self) -> None:
        from hivesos.broker import Broker, LaunchRequest
        from hivesos.store import Store
        from tests.fakes import FakeAdapter

        def launch(store: Store, claude_run: Run, wp: str):  # type: ignore[no-untyped-def]
            broker = Broker(store, {"claude-code": FakeAdapter(), "codex": FakeAdapter("codex")}, env={"PATH": "p"},
                            auth=auth.session_reader(env={"PATH": "p"}, home=self.home, claude=CLAUDE, codex=CODEX, run=both(claude_run, Run(0, "", "Logged in using ChatGPT\n"))))
            return [broker.launch(LaunchRequest(root_id="r", work_package=f"{wp}{n}", attempt=1, invocation_id=f"inv-{wp}{n}", role="general-worker",
                                                task="do the work")) for n in range(3)]

        store = Store(self.home / "s.db")
        self.addCleanup(store.close)
        store.create_root("r", max_live=12)
        first, second = Run(0, status("api_key")), Run(0, status("claude.ai"))
        self.assertEqual({(o.status, o.reasons) for o in launch(store, first, "a")}, {("blocked", ("auth-mode:claude-code:api_key",))})
        self.assertEqual({o.status for o in launch(store, second, "b")}, {"started"})
        self.assertEqual((len(first.calls), len(second.calls)), (3, 1))  # a blocked reading is read again, a clean one is kept


class ChildEnvTests(unittest.TestCase):
    def test_a_status_command_gets_no_credential_of_any_provider_and_the_rest_is_kept(self) -> None:
        parent = {"PATH": "p", "HOME": "h", "ANTHROPIC_API_KEY": "a", "openai_api_key": "o", "CODEX_ACCESS_TOKEN": "c", "ANTHROPIC_MODEL": "m", "CLAUDE_CODE_SUBAGENT_EFFORT": "low"}
        before = dict(parent)
        self.assertEqual(auth.child_env(parent), {"PATH": "p", "HOME": "h"})
        self.assertEqual(parent, before)


class ReasonVocabularyTests(Files):
    """Only words this module can produce may be stored as a reason, so a buggy reader cannot smuggle text into an event."""

    def test_every_reason_the_readers_produce_is_in_the_vocabulary(self) -> None:
        self.settings("user", {"apiKeyHelper": "x", "env": {name: "v" for name in sorted(argv.CLAUDE_BILLING)}})
        self.put(self.home / ".config" / "anthropic" / "active_config", "x")
        self.put(self.home / ".codex" / "config.toml", 'model_provider = "c"\nopenai_base_url = "u"\nchatgpt_base_url = "u"\nforced_login_method = "api"\nprofile = "p"\n')
        readings = [auth.read_claude(CLAUDE, env={}, home=self.home, project_dir=self.project, run=Run(0, status(m)), windows=False)
                    for m in ("none", "oauth_token", "api_key", "api_key_helper", "third_party", "claude.ai")]
        readings += [auth.read_claude(CLAUDE, env={}, home=self.home, run=Run(None, "", ""), windows=False)]
        readings += [auth.read_codex(CODEX, env={}, home=self.home, run=Run(*r)) for r in ((0, "", "Logged in using ChatGPT\n"), (0, "", "other"), (1, "", ""))]
        reasons = {(r.provider, b) for r in readings for b in r.blockers}
        self.assertGreaterEqual(len(reasons), 30)
        for provider, reason in sorted(reasons):
            self.assertTrue(auth.is_reason(provider, reason), reason)

    def test_anything_else_is_not_a_reason(self) -> None:
        for provider, reason in (("claude-code", f"auth-mode:claude-code:{SECRET}"), ("claude-code", "auth-mode:codex:api_key"), ("codex", "auth-mode:codex:api_key"),
                                 ("claude-code", "auth-config:claude-code:env:SERVICE_API_KEY"), ("claude-code", "auth-config:claude-code:env:"),
                                 ("claude-code", "auth-config:claude-code:env:anthropic_api_key"), ("codex", "auth-config:codex:env:OPENAI_API_KEY"),
                                 ("codex", "auth-config:codex:env:ANTHROPIC_API_KEY"), ("claude-code", "auth-mode:claude-code:env:ANTHROPIC_API_KEY"),
                                 ("claude-code", "has a space"), ("claude-code", ""), ("claude-code", "auth-mode:claude-code:chatgpt"),
                                 ("claude-code", "auth-mode:claude-code:claude.ai"), ("codex", "auth-mode:codex:none"), ("fake", "auth-mode:fake:unreadable"),
                                 ("claude-code", "auth-mode:claude-code:unreadable\n"), ("claude-code", None), ("claude-code", 5)):
            self.assertFalse(auth.is_reason(provider, reason), reason)  # type: ignore[arg-type]


class RunnerTests(unittest.TestCase):
    def py(self, code: str, env=None, timeout: float = 20.0):  # type: ignore[no-untyped-def]
        return auth.run_cli([sys.executable, "-c", code], env if env is not None else dict(os.environ), timeout)

    def test_it_returns_the_exit_code_and_both_streams_as_text(self) -> None:
        # bytes, because a Windows child translates a printed newline to CR LF on its own
        self.assertEqual(self.py("import sys; sys.stdout.buffer.write(b'out\\n'); sys.stderr.buffer.write(b'err\\n'); sys.exit(3)"), (3, "out\n", "err\n"))

    def test_the_child_gets_exactly_the_environment_it_is_given(self) -> None:
        env = dict(os.environ)
        env.pop("HIVES_PARENT_ONLY", None)
        env["HIVES_PASSED"] = "yes"
        with mock.patch.dict(os.environ, {"HIVES_PARENT_ONLY": "leak"}):
            rc, out, _ = self.py("import os; print(os.environ.get('HIVES_PASSED'), os.environ.get('HIVES_PARENT_ONLY'))", env)
        self.assertEqual((rc, out.strip()), (0, "yes None"))

    def test_a_run_whose_end_cannot_be_confirmed_reads_as_no_result(self) -> None:
        for confirmed, want in ((False, (None, "", "")), (True, (0, "", ""))):
            tree = mock.Mock()
            tree.poll.return_value = 0
            tree.terminate.return_value = Termination(confirmed, "stand-in")
            with mock.patch.object(auth, "start", return_value=tree), mock.patch.object(auth, "_text", return_value=""):
                self.assertEqual(auth.run_cli(["x"], {}, 5.0), want)

    def test_a_run_that_outlasts_its_limit_is_ended_and_reads_as_no_result(self) -> None:
        started = time.monotonic()
        self.assertEqual(self.py("import time; time.sleep(60)", timeout=0.5), (None, "", ""))
        self.assertLess(time.monotonic() - started, 30)

    def test_a_process_that_outlasts_its_limit_is_really_gone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp, "pid")
            code = f"import os, time, pathlib; pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); time.sleep(60)"
            self.assertEqual(self.py(code, timeout=1.5), (None, "", ""))
            pid = int(pidfile.read_text())
            try:
                self.assertFalse(proctree.pid_alive(pid))
            finally:
                if proctree.pid_alive(pid):
                    os.kill(pid, 9)

    def test_a_child_the_command_leaves_behind_is_ended_too(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp, "pid")
            code = ("import subprocess, sys, pathlib; "
                    "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
                    f"pathlib.Path({str(pidfile)!r}).write_text(str(c.pid))")
            self.assertEqual(self.py(code)[0], 0)
            pid = int(pidfile.read_text())
            try:
                self.assertFalse(proctree.pid_alive(pid))
            finally:
                if proctree.pid_alive(pid):
                    os.kill(pid, 9)

    def test_output_is_capped_and_bad_bytes_do_not_raise(self) -> None:
        rc, out, _ = self.py("import sys; sys.stdout.buffer.write(b'\\xff' + b'a' * 300000)")
        self.assertEqual(rc, 0)
        self.assertEqual(len(out), auth.MAX_OUTPUT)
        self.assertTrue(out.startswith("�"))

    def test_a_program_that_cannot_start_raises_the_process_error(self) -> None:
        with self.assertRaises(ProcError):
            auth.run_cli([str(Path(sys.executable).parent / "no-such-program-xyz")], dict(os.environ), 5.0)

    def test_the_status_files_are_removed_afterwards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(tempfile, "tempdir", tmp):
            self.py("print('x')")
            self.assertEqual(list(Path(tmp).iterdir()), [])


class BuilderTests(unittest.TestCase):
    def test_the_two_status_calls_are_exactly_these_argument_lists(self) -> None:
        self.assertEqual(argv.claude_auth_status_argv(CLAUDE), [CLAUDE, "auth", "status"])
        self.assertEqual(argv.codex_login_status_argv(CODEX), [CODEX, "login", "status"])
        self.assertEqual(argv.version_argv(CLAUDE), [CLAUDE, "--version"])
        for bad in ("claude", "", "./claude"):
            with self.assertRaises(argv.ArgvError):
                argv.claude_auth_status_argv(bad)
            with self.assertRaises(argv.ArgvError):
                argv.codex_login_status_argv(bad)
            with self.assertRaises(argv.ArgvError):
                argv.version_argv(bad)


if __name__ == "__main__":
    unittest.main()
