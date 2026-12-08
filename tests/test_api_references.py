# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every flag and variable the builders use is backed by an ApiReference record (HIVESOS.md section 7.4)."""
import ast
import json
import os
import re
import sys
import unittest
from pathlib import Path

from hivesos import apiref, argv, schema

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "docs" / "api-references"
OFFICIAL_HOSTS = {"code.claude.com", "learn.chatgpt.com", "developers.openai.com", "docs.python.org", "learn.microsoft.com",
                  "pubs.opengroup.org", "git-scm.com", "platform.claude.com",
                  "man7.org"}  # the HTML manual that kernel.org/doc/man-pages points to
EXPECTED = {"claude-code-managed-settings", "claude-code-server-managed-cache", "anthropic-config-directory", "codex-managed-configuration",
            "codex-system-config", "claude-code-headless-call", "claude-code-environment-variables", "claude-code-subagent-frontmatter",
            "codex-exec-call", "codex-api-key-variables", "codex-app-server-model-list",
            "python-subprocess-popen", "python-os-killpg", "python-os-kill", "python-os-open-fchmod", "posix-kill-null-signal",
            "posix-killpg-equivalence", "posix-setsid", "posix-signal-kill-and-term", "windows-createjobobjectw", "windows-openprocess",
            "windows-assignprocesstojobobject", "windows-terminatejobobject", "windows-queryinformationjobobject",
            "windows-getexitcodeprocess", "windows-closehandle",
            "claude-code-auth-status", "claude-code-authentication", "claude-code-api-key-helper", "claude-code-settings-files",
            "claude-code-credential-variables", "codex-login-status", "codex-auth-credentials", "codex-config-routing-keys",
            "claude-code-version-flag", "codex-version-flag", "git-rev-parse-show-toplevel", "git-status-porcelain", "git-global-options",
            "python-platform-info", "python-shutil-which",
            "linux-prctl-child-subreaper", "linux-proc-pid-environ", "linux-waitpid-echild", "python-os-waitpid-pipe",
            "python-signal-signal", "python-select-poll", "python-subprocess-supervisor", "python-ctypes-cdll", "windows-process-creation-flags",
            "windows-createtoolhelp32snapshot", "windows-thread32first", "windows-thread32next", "windows-threadentry32", "windows-openthread",
            "windows-resumethread", "windows-thread-access-rights",
            "python-os-waitid", "python-os-exit", "python-command-line-isolated", "windows-getprocessidofthread"}
UNDOCUMENTED = {"codex-version-flag"}  # a read-only call whose only source is the installed client's help, recorded as unverified (RT-23)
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
            self.assertEqual(doc["record_type"], "api-reference", name)
            self.assertEqual(doc["verdict"], "unavailable" if name in UNDOCUMENTED else "matches", name)

    def test_an_undocumented_call_says_so_and_is_read_only(self) -> None:
        for name in UNDOCUMENTED:
            doc = REFS[name]
            self.assertIn("does not describe", doc["enums_and_constraints_read"], name)
            self.assertIn("read-only", doc["call_as_planned_and_as_made"], name)
            self.assertIn("unverified", doc["limitations"], name)

    def test_each_source_is_an_official_https_page_with_a_hash_and_a_time(self) -> None:
        for name, doc in REFS.items():
            url = doc["official_url"]
            self.assertTrue(url.startswith("https://"), name)
            self.assertIn(url.split("/")[2], OFFICIAL_HOSTS, name)
            self.assertRegex(doc["content_sha_256"], r"^[0-9a-f]{64}$", name)
            self.assertRegex(doc["retrieval_timestamp"], r"^2026-12-\d\dT\d\d:\d\d:\d\dZ$", name)
            self.assertGreaterEqual(doc["retrieval_timestamp"], "2026-12-02T", name)
            self.assertIn("no live provider call", doc["limitations"].lower(), name)


class ConventionTests(unittest.TestCase):
    """The three free-text fields follow the JSON convention hivesos.apiref reads, so the verifier can check every record."""

    def test_each_record_parses_to_the_verifier_convention(self) -> None:
        for name, doc in REFS.items():
            self.assertIsNotNone(apiref._names(doc["parameters"], True), name)
            self.assertIsNotNone(apiref._names(doc["required_fields"], True), name)
            call = apiref._call(doc["call_as_planned_and_as_made"])
            self.assertIsNotNone(call, name)
            self.assertIn(call["made"], (None, call["planned"]), name)  # the verifier rejects a made call that is not the planned one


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
        claude = " ".join(REFS[n]["parameters"] for n in ("claude-code-environment-variables", "claude-code-credential-variables", "claude-code-authentication",
                                                    "anthropic-config-directory"))
        for name in sorted(argv.CLAUDE_BILLING | argv.CLAUDE_IDENTITY) + ["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"]:
            self.assertRegex(claude, rf"(?<![A-Z0-9_]){name}(?![A-Z0-9_])", name)
        self.assertIn("v2.1.217 or later", REFS["claude-code-environment-variables"]["enums_and_constraints_read"])
        codex = " ".join(REFS[n]["parameters"] for n in ("codex-api-key-variables", "codex-auth-credentials"))
        for name in sorted(argv.CODEX_BILLING):
            self.assertRegex(codex, rf"(?<![A-Z0-9_]){name}(?![A-Z0-9_])", name)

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


PROCTREE = (ROOT / "hivesos" / "proctree.py").read_text(encoding="utf-8")
# Written out here from the Microsoft Learn pages (docs/api-references/), not taken from the module under test.
DOC_ACCOUNTING_ORDER = ["TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime", "TotalPageFaultCount",
                        "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses"]


class ProcessControlTraceTests(unittest.TestCase):
    def test_every_windows_call_the_adapter_makes_has_its_own_record(self) -> None:
        used = set(re.findall(r"_k32\.(\w+)\.argtypes|_k32\.(\w+)\(", PROCTREE))
        used = {a or b for a, b in used}
        self.assertEqual(used, {"CreateJobObjectW", "OpenProcess", "AssignProcessToJobObject", "TerminateJobObject",
                                "QueryInformationJobObject", "GetExitCodeProcess", "CloseHandle", "CreateToolhelp32Snapshot", "Thread32First",
                                "Thread32Next", "OpenThread", "GetProcessIdOfThread", "ResumeThread"})
        recorded = " ".join(REFS[n]["endpoint_or_method_or_flag"] for n in REFS if n.startswith("windows-"))
        for name in used:
            self.assertIn(f"{name}(", recorded, name)

    def test_every_windows_constant_matches_the_documented_value(self) -> None:
        consts = dict(re.findall(r"^    (PROCESS_\w+|STILL_ACTIVE|CREATE_SUSPENDED|TH32CS_\w+|THREAD_\w+) = (\S+)$", PROCTREE, re.M))
        self.assertEqual(set(consts), {"PROCESS_TERMINATE", "PROCESS_SET_QUOTA", "PROCESS_QUERY_LIMITED_INFORMATION", "STILL_ACTIVE",
                                       "CREATE_SUSPENDED", "TH32CS_SNAPTHREAD", "THREAD_SUSPEND_RESUME",
                                       "THREAD_QUERY_LIMITED_INFORMATION"})
        text = " ".join(blob(REFS[n]) for n in REFS if n.startswith("windows-"))
        for name, value in consts.items():
            self.assertIn(f"{name} ({value})", text, name)
        self.assertIn("JOB_OBJECT_BASIC_ACCOUNTING = 1\n", PROCTREE)
        self.assertIn("JobObjectBasicAccountingInformation (1)", REFS["windows-queryinformationjobobject"]["enums_and_constraints_read"])

    def test_the_accounting_structure_has_the_documented_members_in_the_documented_order(self) -> None:
        block = PROCTREE[PROCTREE.index("class _Accounting"):PROCTREE.index("_k32 = ")]
        self.assertEqual(re.findall(r'\("(\w+)", ', block), DOC_ACCOUNTING_ORDER)
        text = REFS["windows-queryinformationjobobject"]["limitations"]
        self.assertEqual(sorted(n for n in DOC_ACCOUNTING_ORDER if n in text), sorted(DOC_ACCOUNTING_ORDER))
        self.assertEqual(block.count("c_longlong"), 4)

    def test_every_posix_and_python_call_the_adapter_makes_is_recorded(self) -> None:
        recorded = " ".join(blob(REFS[n]) for n in REFS if n.startswith(("python-", "posix-", "linux-")))
        for call in ("os.killpg(", "os.kill(", "os.open(", "os.fchmod(", "subprocess.Popen(", "start_new_session", "SIGTERM", "SIGKILL", "setsid",
                     "os.pipe(", "os.read(", "os.write(", "os.set_blocking(", "os.waitpid(", "os.waitstatus_to_exitcode(", "signal.signal(",
                     "select.poll(", "send_signal(", "pass_fds", "creationflags", "PR_SET_CHILD_SUBREAPER", "ctypes.CDLL(", "/proc/self/environ",
                     "os.waitid(", "WNOWAIT", "os._exit(", '"-I", "-S"', "SIGCHLD", "SIG_DFL"):
            self.assertIn(call, PROCTREE, call)
            self.assertIn(call.replace("/proc/self/", "/proc/pid/") if call.startswith("/proc/") else call, recorded, call)

    def test_the_prctl_number_and_the_thread_structure_match_the_records(self) -> None:
        self.assertIn("PR_SET_CHILD_SUBREAPER = 36  # linux/prctl.h\n", PROCTREE)
        self.assertIn("36 is PR_SET_CHILD_SUBREAPER", REFS["linux-prctl-child-subreaper"]["limitations"])
        block = PROCTREE[PROCTREE.index("class _ThreadEntry"):PROCTREE.index("class _Accounting")]
        order = re.findall(r'\("(\w+)", ', block)
        self.assertEqual(order, ["dwSize", "cntUsage", "th32ThreadID", "th32OwnerProcessID", "tpBasePri", "tpDeltaPri", "dwFlags"])
        self.assertIn("Members in order: " + ", ".join(order), REFS["windows-threadentry32"]["limitations"])
        self.assertEqual(block.count("wintypes.LONG"), 2)

    def test_the_windows_hazard_that_forces_a_platform_adapter_is_recorded(self) -> None:
        text = REFS["python-os-kill"]["enums_and_constraints_read"]
        self.assertIn("unconditionally killed", text)
        fn = next(n for n in ast.walk(ast.parse(PROCTREE)) if isinstance(n, ast.FunctionDef) and n.name == "pid_alive")
        branch = next(s for s in fn.body if isinstance(s, ast.If) and getattr(s.test, "id", "") == "WINDOWS")

        def always_returns(stmts: list) -> bool:
            last = stmts[-1]
            return isinstance(last, ast.Return) or (isinstance(last, ast.Try) and always_returns(last.body))
        self.assertTrue(always_returns(branch.body), "the Windows branch of pid_alive must return before any POSIX call")
        kills = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "os.kill"]
        self.assertEqual(len(kills), 1)
        self.assertGreater(kills[0].lineno, branch.end_lineno, "os.kill is reachable only after the Windows branch")


if __name__ == "__main__":
    unittest.main()
