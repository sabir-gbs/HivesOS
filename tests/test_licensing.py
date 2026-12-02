# SPDX-License-Identifier: AGPL-3.0-or-later
"""The licensing promises in README, NOTICE and CITATION must hold in the files."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADER = "# SPDX-License-Identifier: AGPL-3.0-or-later"
SKIP = {".git", "__pycache__", ".venv"}


def python_files() -> list[Path]:
    return [p for p in ROOT.rglob("*.py") if not SKIP & set(p.relative_to(ROOT).parts)]


class LicensingTests(unittest.TestCase):
    def test_every_python_file_carries_the_spdx_header(self) -> None:
        files = python_files()
        self.assertGreater(len(files), 0)
        missing = [str(p.relative_to(ROOT)) for p in files if p.read_text(encoding="utf-8").split("\n", 1)[0] != HEADER]
        self.assertEqual(missing, [])

    def test_license_files_hold_the_real_texts(self) -> None:
        agpl = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("GNU AFFERO GENERAL PUBLIC LICENSE", agpl)
        self.assertIn("Version 3, 19 November 2007", agpl)
        docs = (ROOT / "LICENSE-DOCS").read_text(encoding="utf-8")
        self.assertIn("Attribution-ShareAlike 4.0 International", docs)

    def test_notice_states_the_split_and_the_attribution_terms(self) -> None:
        notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
        for needle in ("AGPL-3.0-or-later", "CC BY-SA 4.0", "based on HivesOS", "section 7"):
            self.assertIn(needle, notice)

    def test_citation_declares_both_licenses(self) -> None:
        cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
        self.assertIn("AGPL-3.0-or-later", cff)
        self.assertIn("CC-BY-SA-4.0", cff)


if __name__ == "__main__":
    unittest.main()
