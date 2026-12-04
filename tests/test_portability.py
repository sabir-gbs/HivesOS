# SPDX-License-Identifier: AGPL-3.0-or-later
"""Guards that keep HivesOS identical on macOS, Linux and Windows.

Windows differs from the others in three ways that break silently: text-mode writes turn LF into CRLF,
the default text encoding is the locale code page (before Python 3.15), and POSIX-only modules do not import.
"""
import ast
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hivesos import specgen

ROOT = Path(__file__).resolve().parent.parent
# A documented system configuration directory is data the product must read on that platform, not an accidental path. Each one names the
# ApiReference record that documents it.
DOCUMENTED_SYSTEM_DIRS = {"/etc/codex": "codex-managed-configuration", "/etc/claude-code": "claude-code-managed-settings"}
SOURCES = [p for d in ("hivesos", "examples") for p in sorted((ROOT / d).rglob("*.py"))]
POSIX_OR_WINDOWS_ONLY = {"fcntl", "pwd", "grp", "termios", "resource", "syslog", "msvcrt", "winreg", "_winapi"}
GENERATED = ("registry/roles.json", "policies/timeouts.json", "docs/roles.md", "schemas/common.schema.json", "schemas/finding.schema.json")


def calls(tree: ast.AST):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)]


def kwarg(call: ast.Call, name: str):
    return next((k.value for k in call.keywords if k.arg == name), None)


class GeneratedFileTests(unittest.TestCase):
    def test_specgen_writes_lf_even_where_text_mode_would_write_crlf(self) -> None:
        written = []
        real = Path.write_text

        def spy(self, data, encoding=None, errors=None, newline=None):
            written.append((self.name, encoding, newline))
            return real(self, data, encoding=encoding, errors=errors, newline=newline)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(specgen, "ROOT", Path(tmp)), \
                mock.patch.object(Path, "write_text", spy), mock.patch("builtins.print"):
            self.assertEqual(specgen.main([]), 0)
        names = {n for n, _, _ in written}
        self.assertTrue({"roles.json", "roles.md", "timeouts.json", "common.schema.json", "scan-record.schema.json"} <= names)
        for name, encoding, newline in written:
            self.assertEqual((encoding, newline), ("utf-8", "\n"), name)

    def test_committed_generated_files_have_no_carriage_returns(self) -> None:
        for rel in GENERATED:
            self.assertNotIn(b"\r", (ROOT / rel).read_bytes(), rel)


class SourceRulesTests(unittest.TestCase):
    def test_sources_were_found(self) -> None:
        self.assertGreaterEqual(len(SOURCES), 5)

    def test_every_text_file_call_names_its_encoding(self) -> None:
        for path in SOURCES:
            for c in calls(ast.parse(path.read_text(encoding="utf-8"))):
                f = c.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                low_level = isinstance(f, ast.Attribute) and getattr(f.value, "id", "") == "os"  # os.open takes flags and returns a descriptor, no text
                if name in {"read_text", "write_text"} or (name == "open" and not low_level and not self._is_binary(c)):
                    self.assertIsNotNone(kwarg(c, "encoding"), f"{path.relative_to(ROOT)}:{c.lineno} {name}")

    @staticmethod
    def _is_binary(call: ast.Call) -> bool:
        mode = kwarg(call, "mode") or (call.args[1] if len(call.args) > 1 else None)
        return isinstance(mode, ast.Constant) and "b" in str(mode.value)

    def test_no_shell_invocation(self) -> None:
        for path in SOURCES:
            for c in calls(ast.parse(path.read_text(encoding="utf-8"))):
                flag = kwarg(c, "shell")
                self.assertFalse(isinstance(flag, ast.Constant) and flag.value, f"{path.relative_to(ROOT)}:{c.lineno}")
                f = c.func
                self.assertFalse(isinstance(f, ast.Attribute) and f.attr in {"system", "popen"}
                                 and getattr(f.value, "id", "") == "os", f"{path.relative_to(ROOT)}:{c.lineno}")

    def test_no_platform_only_imports_outside_an_adapter(self) -> None:
        for path in SOURCES:
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
                for m in mods:
                    self.assertNotIn(m.split(".")[0], POSIX_OR_WINDOWS_ONLY, f"{path.relative_to(ROOT)}:{n.lineno}")

    def test_no_hardcoded_posix_paths(self) -> None:
        for path in SOURCES:
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    if n.value in DOCUMENTED_SYSTEM_DIRS:
                        continue
                    self.assertFalse(n.value.startswith(("/tmp", "/Users", "/home", "/etc", "/var")), f"{path.relative_to(ROOT)}:{n.lineno}")

    def test_each_allowed_system_directory_is_in_its_api_reference(self) -> None:
        for directory, record in DOCUMENTED_SYSTEM_DIRS.items():
            data = json.loads((ROOT / "docs" / "api-references" / f"{record}.json").read_text(encoding="utf-8"))
            self.assertIn(directory, data["enums_and_constraints_read"], record)


if __name__ == "__main__":
    unittest.main()
