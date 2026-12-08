# SPDX-License-Identifier: AGPL-3.0-or-later
"""One version source. Every place that states the version must agree with it."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?$")


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class VersionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.version = read("VERSION").strip()

    def test_version_file_is_semver(self) -> None:
        self.assertRegex(self.version, SEMVER)

    def test_spec_header_matches_the_release_number(self) -> None:
        spec = re.search(r"\*\*Version:\*\* (\S+)", read("HIVESOS.md")).group(1)
        self.assertEqual(spec, self.version.split("-")[0])

    def test_citation_matches(self) -> None:
        cff = re.search(r'^version: "?([^"\n]+)"?$', read("CITATION.cff"), re.M)
        self.assertIsNotNone(cff, "CITATION.cff has no version key")
        self.assertEqual(cff.group(1), self.version)

    def test_changelog_has_the_matching_heading(self) -> None:
        expected = "## [Unreleased]" if "-" in self.version else f"## [{self.version}]"
        self.assertIn(expected, read("CHANGELOG.md").splitlines())


if __name__ == "__main__":
    unittest.main()
