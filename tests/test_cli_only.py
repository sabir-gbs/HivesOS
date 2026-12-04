# SPDX-License-Identifier: AGPL-3.0-or-later
"""Provider calls are command-line tools under the owner's own login, never an API (owner rule, 2026-12-02).

This guards the product code: no provider SDK, no model-API host, and no credential variable read anywhere except
the one module that strips them from child environments.
"""
import ast
import unittest
from pathlib import Path

from hivesos import argv

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [p for d in ("hivesos", "examples") for p in sorted((ROOT / d).rglob("*.py"))]
SDKS = {"anthropic", "openai", "httpx", "requests", "aiohttp", "boto3", "botocore", "litellm", "cohere", "mistralai", "google"}
HOSTS = ("api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com", "bedrock-runtime", "aiplatform.googleapis.com")
CREDENTIAL_NAMES = {n.upper() for n in argv.CLAUDE_BILLING | argv.CODEX_BILLING}


def tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


class CliOnlyTests(unittest.TestCase):
    def test_sources_were_found(self) -> None:
        self.assertGreaterEqual(len(SOURCES), 8)

    def test_no_provider_sdk_is_imported(self) -> None:
        for path in SOURCES:
            for n in ast.walk(tree(path)):
                mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""] if isinstance(n, ast.ImportFrom) else []
                for m in mods:
                    self.assertNotIn(m.split(".")[0], SDKS, f"{path.relative_to(ROOT)}:{n.lineno} imports {m}")

    def test_no_model_api_host_or_api_key_header_appears(self) -> None:
        for path in SOURCES:
            for n in ast.walk(tree(path)):
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    low = n.value.lower()
                    for bad in HOSTS + ("x-api-key", "bearer "):
                        self.assertNotIn(bad, low, f"{path.relative_to(ROOT)}:{n.lineno}")

    def test_credential_variables_are_named_only_in_the_module_that_strips_them(self) -> None:
        for path in SOURCES:
            if path == ROOT / "hivesos" / "argv.py":
                continue
            for n in ast.walk(tree(path)):
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    self.assertNotIn(n.value.upper(), CREDENTIAL_NAMES, f"{path.relative_to(ROOT)}:{n.lineno}")

    def test_the_builders_never_pass_a_credential_on_the_command_line(self) -> None:
        import sys
        c = argv.claude_argv(sys.executable, model="m", effort="high")
        x = argv.codex_exec_argv(sys.executable, model="m", effort="high", sandbox="read-only", workdir=str(ROOT))
        for a in c + x:
            for bad in ("api-key", "api_key", "base-url", "token", "--with-api-key"):
                self.assertNotIn(bad, a.lower())


if __name__ == "__main__":
    unittest.main()
