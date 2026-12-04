# SPDX-License-Identifier: AGPL-3.0-or-later
"""The read-only inventory: HIVESOS.md section 3 items 1 and 7, stage S1.

Every process is a fake runner, so no client is started. The inventory reports what the host, the project and the two clients are,
and never a path, a file name, an account detail or a value.
"""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hivesos import argv, inventory
from hivesos.store import HARD_CEILING

EXE = str(Path(sys.executable).resolve())  # any absolute path: nothing here is started
CLAUDE_EXE, CODEX_EXE, GIT_EXE = (str(Path(EXE).with_name(n)) for n in ("claude", "codex", "git"))
SECRET_NAME = "private-customer-list.csv"
CLAUDE_STATUS = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "someone@example.test"})


class World:
    """A fake machine: which tools exist, what each command prints, and every command that was run."""

    def __init__(self, *, claude="2.1.336 (Claude Code)", codex="codex-cli 0.174.0", git_root: bool = True,
                 status: bytes = b" M a.py\0?? " + SECRET_NAME.encode() + b"\0", claude_auth=(0, CLAUDE_STATUS, ""), codex_auth=(0, "", "Logged in using ChatGPT\n"),
                 version_rc: int = 0, root_is_parent: bool = False, status_rc: int = 0) -> None:
        self.version_rc, self.root_is_parent, self.status_rc = version_rc, root_is_parent, status_rc
        self.tools = {"claude": CLAUDE_EXE, "codex": CODEX_EXE, "git": GIT_EXE}
        self.out = {"claude": claude, "codex": codex}
        if claude is None:
            self.tools["claude"] = None
        if codex is None:
            self.tools["codex"] = None
        self.git_root, self.status = git_root, status
        self.claude_auth, self.codex_auth = claude_auth, codex_auth
        self.calls: list[list[str]] = []
        self.paths: list[str | None] = []

    def which(self, name, path=None):  # type: ignore[no-untyped-def]
        self.paths.append(path)
        return self.tools.get(name)

    def run(self, args, env, timeout):  # type: ignore[no-untyped-def]
        self.calls.append(list(args))
        rest = list(args[1:])
        if rest == ["--version"]:
            return self.version_rc, f"{self.out[Path(args[0]).name]}\n", ""
        if rest == ["auth", "status"]:
            return self.claude_auth
        if rest == ["login", "status"]:
            return self.codex_auth
        if rest[:1] == ["--no-optional-locks"] and rest[3:] == ["rev-parse", "--show-toplevel"]:
            root = Path(rest[2]).parent if self.root_is_parent else Path(rest[2])
            return (0, str(root) + "\n", "") if self.git_root else (128, "", "fatal: not a git repository")
        if rest[:1] == ["--no-optional-locks"] and rest[3:] == ["status", "--porcelain=v1", "-z"]:
            return self.status_rc, self.status.decode("utf-8"), ""
        raise AssertionError(f"unexpected command {rest}")


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name, "home")
        self.project = Path(tmp.name, "project")
        self.home.mkdir()
        self.project.mkdir()
        self.env = {"PATH": "p1"}

    def collect(self, world: World, **kw):  # type: ignore[no-untyped-def]
        return inventory.collect(kw.pop("env", self.env), home=self.home, project_dir=self.project, run=world.run, which=world.which)


class HostTests(Base):
    def test_the_host_is_the_three_documented_platform_values_and_the_python_version(self) -> None:
        with mock.patch("platform.system", return_value="Linux"), mock.patch("platform.release", return_value="6.1"), \
                mock.patch("platform.machine", return_value="AMD64"):
            host = self.collect(World())["host"]
        self.assertEqual((host["system"], host["release"], host["machine"]), ("Linux", "6.1", "AMD64"))
        self.assertEqual(host["python"], ".".join(str(n) for n in sys.version_info[:3]))

    def test_an_empty_platform_value_is_reported_as_unknown(self) -> None:
        with mock.patch("platform.system", return_value=""), mock.patch("platform.release", return_value=""), mock.patch("platform.machine", return_value=""):
            host = self.collect(World())["host"]
        self.assertEqual((host["system"], host["release"], host["machine"]), ("unknown", "unknown", "unknown"))


class ClientTests(Base):
    def test_each_client_is_found_through_the_path_of_the_environment_it_is_given(self) -> None:
        world = World()
        self.collect(world, env={"Path": "from-env"})
        self.assertEqual(set(world.paths), {"from-env"})  # a name in any letter case, never the process environment

    def test_a_found_client_reports_its_version_and_a_good_login(self) -> None:
        c = self.collect(World())["clients"]
        self.assertEqual((c["claude-code"]["found"], c["claude-code"]["version"], c["claude-code"]["auth"], c["claude-code"]["blockers"]), (True, "2.1.336", "claude.ai", []))
        self.assertEqual((c["codex"]["found"], c["codex"]["version"], c["codex"]["auth"], c["codex"]["blockers"]), (True, "0.174.0", "chatgpt", []))

    def test_a_missing_client_is_a_blocker_and_nothing_is_run_for_it(self) -> None:
        world = World(codex=None)
        inv = self.collect(world)
        self.assertEqual(inv["clients"]["codex"], {"found": False, "version": None, "auth": None, "blockers": ["no-client:codex"]})
        self.assertIn("no-client:codex", inv["blockers"])
        self.assertFalse([c for c in world.calls if c[1:] in (["login", "status"],)])

    def test_the_version_is_the_first_dotted_number_and_nothing_else_is_kept(self) -> None:
        for text, want in (("2.1.336 (Claude Code)", "2.1.336"), ("codex-cli 0.174.0", "0.174.0"), ("v10.20.30-beta", "10.20.30"), ("no number here", None), ("1.2", None), ("", None)):
            self.assertEqual(inventory.parse_version(text), want, text)

    def test_an_unreadable_version_is_unknown_and_listed_as_unverified(self) -> None:
        inv = self.collect(World(claude="garbage"))
        self.assertIsNone(inv["clients"]["claude-code"]["version"])
        self.assertIn("version:claude-code", inv["unverified"])

    def test_a_version_command_that_fails_gives_no_version_even_if_it_printed_one(self) -> None:
        inv = self.collect(World(version_rc=1))
        self.assertEqual((inv["clients"]["claude-code"]["version"], inv["clients"]["codex"]["version"]), (None, None))
        self.assertEqual(inv["unverified"][:2], ["version:claude-code", "version:codex"])

    def test_a_client_that_is_not_found_has_no_version_entry_in_the_unverified_list(self) -> None:
        inv = self.collect(World(codex=None))
        self.assertEqual(inv["unverified"], [])

    def test_a_login_that_is_not_the_subscription_blocks_and_names_what_it_found(self) -> None:
        inv = self.collect(World(claude_auth=(0, json.dumps({"authMethod": "api_key", "email": "someone@example.test"}), "")))
        self.assertEqual(inv["clients"]["claude-code"]["blockers"], ["auth-mode:claude-code:api_key"])
        self.assertEqual(inv["blockers"], ["auth-mode:claude-code:api_key"])
        self.assertNotIn("someone@example.test", json.dumps(inv))

    def test_the_codex_version_is_marked_as_coming_from_an_undocumented_flag(self) -> None:
        self.assertIn("version-source:codex", self.collect(World())["unverified"])

    def test_the_concurrency_safeguard_follows_the_documented_client_version(self) -> None:
        self.assertTrue(self.collect(World(claude="2.1.217 (Claude Code)"))["concurrency"]["claude_safeguards"])
        self.assertFalse(self.collect(World(claude="2.1.216 (Claude Code)"))["concurrency"]["claude_safeguards"])
        self.assertFalse(self.collect(World(claude=None))["concurrency"]["claude_safeguards"])


class ConcurrencyAndQuotaTests(Base):
    def test_the_ceiling_is_the_stricter_of_the_spec_and_the_legacy_workflow_until_cutover(self) -> None:
        c = self.collect(World())["concurrency"]
        self.assertEqual((c["spec_ceiling"], c["legacy_ceiling"], c["effective"]), (HARD_CEILING, 10, 10))
        self.assertEqual(inventory.LEGACY_CEILING, 10)

    def test_quota_is_never_manufactured(self) -> None:
        self.assertEqual(self.collect(World())["quota"], "unknown")


class ProjectTests(Base):
    def test_a_repository_is_counted_by_entries_and_no_name_or_path_is_kept(self) -> None:
        inv = self.collect(World())
        self.assertEqual(inv["project"]["git"], {"repository": True, "changed": 1, "untracked": 1})
        text = json.dumps(inv)
        for leak in (SECRET_NAME, str(self.project), str(self.home)):
            self.assertNotIn(leak, text)

    def test_a_rename_entry_counts_once_and_its_second_name_is_not_an_entry(self) -> None:
        status = b"R  new.py\0old.py\0 M b.py\0?? c.py\0A  d.py\0"
        self.assertEqual(self.collect(World(status=status))["project"]["git"], {"repository": True, "changed": 3, "untracked": 1})
        self.assertEqual(self.collect(World(status=b"C  new.py\0old.py\0"))["project"]["git"], {"repository": True, "changed": 1, "untracked": 0})
        self.assertEqual(self.collect(World(status=b""))["project"]["git"], {"repository": True, "changed": 0, "untracked": 0})

    def test_a_file_name_that_contains_r_or_c_is_not_taken_for_a_rename(self) -> None:
        status = b" M README.md\0?? CONFIG\0A  Rcfile\0"
        self.assertEqual(self.collect(World(status=status))["project"]["git"], {"repository": True, "changed": 2, "untracked": 1})
        status = b" M CHANGELOG.md\0 M b.py\0 M RELEASE\0"
        self.assertEqual(self.collect(World(status=status))["project"]["git"], {"repository": True, "changed": 3, "untracked": 0})

    def test_a_rename_marked_in_the_second_column_is_also_followed_by_its_other_name(self) -> None:
        status = b" R new.py\0old.py\0 C copy.py\0src.py\0 M z.py\0"
        self.assertEqual(self.collect(World(status=status))["project"]["git"], {"repository": True, "changed": 3, "untracked": 0})

    def test_the_status_call_uses_the_root_that_rev_parse_returned(self) -> None:
        world = World(root_is_parent=True)
        self.collect(world)
        status = [c for c in world.calls if c[-3:] == ["status", "--porcelain=v1", "-z"]]
        self.assertEqual(status[0][3], str(self.project.parent))

    def test_a_status_call_that_fails_leaves_the_counts_unknown_and_unverified(self) -> None:
        inv = self.collect(World(status_rc=128))
        self.assertEqual(inv["project"]["git"], {"repository": True, "changed": None, "untracked": None})
        self.assertIn("git-status", inv["unverified"])

    def test_a_folder_that_is_not_a_repository_says_so(self) -> None:
        self.assertEqual(self.collect(World(git_root=False))["project"]["git"], {"repository": False, "changed": None, "untracked": None})

    def test_git_is_called_with_the_documented_argument_lists_and_never_writes(self) -> None:
        world = World()
        self.collect(world)
        git = [c for c in world.calls if "--no-optional-locks" in c]
        self.assertEqual(git, [[GIT_EXE, "--no-optional-locks", "-C", str(self.project), "rev-parse", "--show-toplevel"],
                               [GIT_EXE, "--no-optional-locks", "-C", str(self.project), "status", "--porcelain=v1", "-z"]])

    def test_a_missing_git_is_reported_and_is_not_a_blocker(self) -> None:
        world = World()
        world.tools["git"] = None
        inv = self.collect(world)
        self.assertEqual(inv["project"]["git"], {"repository": None, "changed": None, "untracked": None})
        self.assertIn("git", inv["unverified"])
        self.assertEqual(inv["blockers"], [])

    def test_the_project_files_are_listed_by_name_of_the_known_files_only(self) -> None:
        (self.project / "HIVESOS.md").write_text("x", encoding="utf-8")
        (self.project / "AGENTS.md").write_text("x", encoding="utf-8")
        (self.project / ".claude" / "agents").mkdir(parents=True)
        (self.project / ".claude" / "agents" / "one.md").write_text("x", encoding="utf-8")
        (self.project / ".claude" / "agents" / SECRET_NAME).write_text("x", encoding="utf-8")
        files = self.collect(World())["project"]["files"]
        (self.project / ".claude" / "agents" / "nested").mkdir()
        self.assertEqual(files, {"HIVESOS.md": True, "AGENTS.md": True, "CLAUDE.md": False, "claude_agents": 2})
        self.assertEqual(self.collect(World())["project"]["files"]["claude_agents"], 2)  # a folder is not an agent file

    def test_the_owners_own_configuration_is_not_read(self) -> None:
        (self.home / ".claude" / "agents").mkdir(parents=True)
        (self.home / ".claude" / "agents" / "mine.md").write_text("private", encoding="utf-8")
        real = open
        opened: list[str] = []

        def spy(file, *a, **k):  # type: ignore[no-untyped-def]
            opened.append(str(file))
            return real(file, *a, **k)

        with mock.patch("builtins.open", spy):
            inv = self.collect(World())
        self.assertEqual([p for p in opened if "agents" in p and str(self.home) in p], [])
        self.assertEqual(inv["owner_config"], "not read")
        self.assertNotIn("mine.md", json.dumps(inv))


class BlockersTests(Base):
    def test_blockers_are_the_clients_in_order_and_empty_when_all_is_well(self) -> None:
        self.assertEqual(self.collect(World())["blockers"], [])
        inv = self.collect(World(claude=None, codex_auth=(0, "", "Logged in using an API key\n")))
        self.assertEqual(inv["blockers"], ["no-client:claude-code", "auth-mode:codex:unrecognised"])

    def test_the_report_environment_is_stripped_before_any_command_runs(self) -> None:
        seen: list[dict] = []
        world = World()
        real = world.run

        def spy(args, env, timeout):  # type: ignore[no-untyped-def]
            seen.append(dict(env))
            return real(args, env, timeout)

        parent = {"PATH": "p1", "ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "y", "CODEX_ACCESS_TOKEN": "z"}
        inventory.collect(parent, home=self.home, project_dir=self.project, run=spy, which=world.which)
        self.assertTrue(seen)
        for env in seen:
            self.assertEqual(sorted(k for k in env if k.upper() in argv.CLAUDE_BILLING | argv.CODEX_BILLING), [])
        self.assertEqual(parent["ANTHROPIC_API_KEY"], "x")  # the caller's mapping is not changed


class ReportTests(Base):
    def test_the_text_report_names_every_section_and_the_blockers(self) -> None:
        text = inventory.report(self.collect(World(codex=None)))
        for word in ("host", "project", "claude-code", "codex", "concurrency", "quota: unknown", "owner configuration: not read", "blockers", "no-client:codex"):
            self.assertIn(word, text)
        self.assertNotIn(str(self.project), text)

    def test_a_clean_report_says_there_are_no_blockers(self) -> None:
        self.assertIn("blockers: none", inventory.report(self.collect(World())))

    def test_the_whole_report_for_a_known_machine(self) -> None:
        with mock.patch("platform.system", return_value="Linux"), mock.patch("platform.release", return_value="6.1"), \
                mock.patch("platform.machine", return_value="AMD64"):
            text = inventory.report(self.collect(World()))
        python = ".".join(str(n) for n in sys.version_info[:3])
        self.assertEqual(text, "\n".join([
            "HivesOS inventory (read only)", f"host: Linux 6.1 AMD64, python {python}", "project: git repository, 1 changed, 1 untracked",
            "project files: HIVESOS.md no, AGENTS.md no, CLAUDE.md no, 0 files in .claude/agents", "claude-code: version 2.1.336, login claude.ai",
            "codex: version 0.174.0, login chatgpt", "concurrency: spec 12, legacy 10, effective 10, claude safeguards yes", "quota: unknown",
            "owner configuration: not read", "unverified: version-source:codex", "blockers: none"]))

    def test_other_report_lines_for_a_missing_client_a_missing_version_and_no_repository(self) -> None:
        text = inventory.report(self.collect(World(codex=None, version_rc=1, git_root=False)))
        for line in ("project: not a git repository", "claude-code: version unknown, login claude.ai", "codex: not found", "unverified: version:claude-code"):
            self.assertIn(line, text)
        world = World()
        world.tools["git"] = None
        self.assertIn("project: git unavailable", inventory.report(self.collect(world)))
        files = {"HIVESOS.md": 1, "AGENTS.md": 0, "CLAUDE.md": 0, "claude_agents": 0}
        self.assertIn("1 changed, unknown untracked", inventory.report({**self.collect(World()), "project": {"git": {"repository": True, "changed": 1, "untracked": None}, "files": files}}))
        self.assertIn("unknown changed, 1 untracked", inventory.report({**self.collect(World()), "project": {"git": {"repository": True, "changed": None, "untracked": 1}, "files": files}}))
        self.assertIn("unverified: none", inventory.report(self.collect(World(codex=None))))

    def test_the_command_defaults_to_the_current_directory_the_process_environment_and_standard_output(self) -> None:
        world = World()
        before = Path.cwd()
        import contextlib
        import os
        os.chdir(self.project)
        self.addCleanup(os.chdir, before)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"PATH": "from-process"}, clear=True), contextlib.redirect_stdout(out):
            code = inventory.main([], home=self.home, run=world.run, which=world.which)
        self.assertEqual((code, set(world.paths), out.getvalue().startswith("HivesOS inventory")), (0, {"from-process"}, True))
        self.assertIn(str(Path.cwd()), [c[3] for c in world.calls if "--no-optional-locks" in c])

    def test_the_command_prints_json_or_text_and_exits_by_the_blockers(self) -> None:
        for flags, ok in ((["--json"], True), ([], True)):
            out, world = io.StringIO(), World()
            code = inventory.main(flags + ["--project", str(self.project)], env=self.env, home=self.home, run=world.run, which=world.which, out=out)
            self.assertEqual(code, 0)
            if ok and flags:
                self.assertEqual(json.loads(out.getvalue())["blockers"], [])
        out, world = io.StringIO(), World(codex=None)
        self.assertEqual(inventory.main(["--project", str(self.project)], env=self.env, home=self.home, run=world.run, which=world.which, out=out), 1)

    def test_the_command_uses_the_environment_and_home_it_is_given(self) -> None:
        world = World()
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "settings.json").write_text(json.dumps({"apiKeyHelper": "x"}), encoding="utf-8")
        out = io.StringIO()
        code = inventory.main(["--json", "--project", str(self.project)], env=self.env, home=self.home, run=world.run, which=world.which, out=out)
        self.assertEqual((code, set(world.paths)), (1, {"p1"}))
        self.assertEqual(json.loads(out.getvalue())["blockers"], ["auth-config:claude-code:apiKeyHelper"])

    def test_a_project_that_does_not_exist_is_refused(self) -> None:
        out, world = io.StringIO(), World()
        with self.assertRaises(SystemExit):
            inventory.main(["--project", str(self.project / "nope")], env=self.env, home=self.home, run=world.run, which=world.which, out=out)


if __name__ == "__main__":
    unittest.main()
