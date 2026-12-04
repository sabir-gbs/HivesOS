# SPDX-License-Identifier: AGPL-3.0-or-later
"""The documented quickstart must keep working."""
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class LeaseDemoTests(unittest.TestCase):
    def test_demo_runs_and_shows_the_documented_behaviour(self) -> None:
        r = subprocess.run([sys.executable, "-m", "examples.lease_demo"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("['granted', 'granted', 'granted', 'queued', 'queued']", r.stdout)
        self.assertIn("refused, slot still held", r.stdout)
        self.assertIn("promoted from queue: ['wp3']", r.stdout)
        self.assertIn("stale holder", r.stdout)
        self.assertIn("live slots: 3", r.stdout)


if __name__ == "__main__":
    unittest.main()
