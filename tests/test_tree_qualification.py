# SPDX-License-Identifier: AGPL-3.0-or-later
"""Qualification eval for whole-process-tree control, one platform at a time (HIVESOS.md section 4.1 item 3, audit finding M-12).

A platform may enter `adapters.TREE_CONTROL_QUALIFIED` only after every case here has passed on that platform, and only by a reviewed
change the owner approved. Every process is a real stub and no provider client is started, so a pass is FAKE_PASS evidence about the
clients and real evidence about the operating system.

What must hold:
- A descendant that leaves the group is ended with the tree: a child in its own session (what Codex's shell tool does), an orphaned
  double-forked daemon, and on Windows a child started in the client's first instant, with the job assignment held back so the
  window is certainly open.
- A client that exits and leaves such a descendant behind is not a finished tree.
- When the proof of containment is lost, the end is not confirmed and the broker keeps the lease and its slot.
"""
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hivesos import adapters, proctree
from hivesos.adapters import CODEX, CliAdapter
from hivesos.auth import AuthReading
from hivesos.broker import Broker
from hivesos.computeruse import host_platform
from hivesos.store import Store
from tests.test_adapters import FAKES, request
from tests.test_proctree import gone, minimal_env, remove_tree, wait_for

WINDOWS = sys.platform == "win32"
# macOS cannot confirm that a tree ended: it has no child subreaper and no fork tracking, so an orphaned descendant that left the group is
# lost to its launcher. These cases are expected to fail there, and an unexpected success fails the run so a change is noticed.
fails_on_macos = unittest.expectedFailure if sys.platform == "darwin" else (lambda case: case)

# Each stub writes the pids of the processes that left the group, as one JSON list, once they exist.
RECORD = """
def record(pids):
    with open(sys.argv[1] + ".tmp", "w") as f:
        json.dump(pids, f)
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
"""
OWN_SESSION_CHILD = "import json, os, subprocess, sys, time" + RECORD + """
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
record([kid.pid])
time.sleep(120)
"""
DAEMON = "import json, os, sys, time" + RECORD + """
first = os.fork()
if first == 0:
    os.setsid()
    if os.fork() == 0:
        record([os.getpid()])
        time.sleep(120)
    os._exit(0)
os.waitpid(first, 0)
if sys.argv[2] == "stay":
    time.sleep(120)
"""
FIRST_INSTANT_CHILD = "import json, os, subprocess, sys, time" + RECORD + """
kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
record([os.getpid(), kid.pid])
if sys.argv[2] == "stay":
    time.sleep(120)
"""
BREAKAWAY_CHILD = "import json, os, subprocess, sys, time" + RECORD + """
subprocess.run([sys.executable, "-c", "pass"], check=True)  # an ordinary child starts, so a refusal below is about breaking away
try:
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
    record([kid.pid])
except OSError as e:
    if e.winerror != 5:  # ERROR_ACCESS_DENIED: the job does not allow breaking away
        raise
    record([os.getpid()])
time.sleep(120)
"""


def kill(pid: int) -> None:
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))  # on Windows os.kill with SIGTERM ends the process
    except OSError:
        pass


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(remove_tree, str(self.dir))
        self.strays: list[int] = []
        self.addCleanup(lambda: [kill(p) for p in self.strays if proctree.pid_alive(p)])  # a failing case leaves no process behind

    def start(self, code: str, *args: str):  # type: ignore[no-untyped-def]
        stub, out = self.dir / "stub.py", self.dir / "pids.json"
        stub.write_text(code, encoding="utf-8", newline="\n")
        tree = proctree.start([sys.executable, str(stub), str(out), *args], env=minimal_env(), cwd=str(self.dir))
        self.addCleanup(tree.close)
        self.addCleanup(tree.terminate, grace=0.2, confirm_within=5)
        return tree, out

    def recorded(self, out: Path) -> list[int]:
        pids = wait_for(out)
        self.strays += pids
        return pids

    def assert_ended(self, tree, pids: list[int]) -> None:  # type: ignore[no-untyped-def]
        ended = tree.terminate(grace=0.5, confirm_within=10)
        self.assertTrue(ended.confirmed, ended.detail)
        self.assertEqual([p for p in pids if not gone(p, 5)], [], "a confirmed end left these processes running")
        self.assertFalse(tree.alive())


@unittest.skipIf(WINDOWS, "sessions and fork are POSIX")
class PosixEscapeTests(Base):
    @fails_on_macos
    def test_a_child_in_its_own_session_is_ended_with_the_tree(self) -> None:
        tree, out = self.start(OWN_SESSION_CHILD)
        pids = self.recorded(out)
        self.assertTrue(proctree.pid_alive(pids[0]))
        self.assert_ended(tree, pids)

    @fails_on_macos
    def test_an_orphaned_daemon_is_ended_with_the_tree(self) -> None:
        tree, out = self.start(DAEMON, "stay")
        self.assert_ended(tree, self.recorded(out))

    @fails_on_macos
    def test_a_client_that_exits_and_leaves_a_daemon_is_not_a_finished_tree(self) -> None:
        tree, out = self.start(DAEMON, "exit")
        pids = self.recorded(out)
        end = time.monotonic() + 20
        while tree.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(tree.poll(), 0, "the client's own exit code is still reported")
        self.assertTrue(tree.alive(), "the daemon keeps the tree alive")
        self.assert_ended(tree, pids)


@unittest.skipUnless(WINDOWS, "job objects exist only on Windows")
class WindowsEscapeTests(Base):
    def late_assignment(self, code: str, *args: str):  # type: ignore[no-untyped-def]
        """Start the stub with the job assignment held back, and report whether the client had already run when it was assigned."""
        real, ran = proctree._k32.AssignProcessToJobObject, []

        def late(job, process):  # type: ignore[no-untyped-def]
            time.sleep(2.0)  # a client that is already running starts its child in this time
            ran.append((self.dir / "pids.json").exists())
            return real(job, process)

        with mock.patch.object(proctree._k32, "AssignProcessToJobObject", late):
            tree, out = self.start(code, *args)
        return tree, out, ran

    def test_the_client_does_not_run_before_it_is_in_the_job_so_its_first_child_is_in_it(self) -> None:
        tree, out, ran = self.late_assignment(FIRST_INSTANT_CHILD, "stay")
        pids = self.recorded(out)
        self.assertEqual(ran, [False], "the client ran before it was placed in the job")
        self.assert_ended(tree, pids)

    def test_a_client_that_exits_at_once_and_leaves_a_child_is_not_a_finished_tree(self) -> None:
        tree, out, _ = self.late_assignment(FIRST_INSTANT_CHILD, "exit")
        pids = self.recorded(out)
        end = time.monotonic() + 20
        while tree.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(tree.poll(), 0)
        self.assertTrue(tree.alive(), "the child keeps the tree alive")
        self.assert_ended(tree, pids)

    def test_a_child_that_asks_to_break_away_cannot_leave(self) -> None:
        tree, out = self.start(BREAKAWAY_CHILD)
        self.assert_ended(tree, self.recorded(out))


class AdapterQualificationTests(Base):
    """The same rules through the real broker and Codex adapter, with the fake client."""

    def setUp(self) -> None:
        super().setUp()
        qualified = mock.patch.object(adapters, "TREE_CONTROL_QUALIFIED", frozenset({host_platform()}))  # this is the qualification run
        qualified.start()
        self.addCleanup(qualified.stop)
        (self.dir / "work").mkdir()
        self.pidfile = self.dir / "shell-child.pid"
        env = {**os.environ, "HIVES_FAKE_PIDFILE": str(self.pidfile)}
        self.adapter = CliAdapter(CODEX, [sys.executable, str(FAKES / "fake_codex.py")], env=env, run_dir=self.dir / "runs",
                                  choose=lambda r: ("gpt-6.2-sol", "high"), workdir=lambda r: str(self.dir / "work"), grace=2.0, confirm_within=10.0)
        self.store = Store(self.dir / "s.db")
        self.addCleanup(self.store.close)
        self.store.create_root("r", max_live=12)
        self.broker = Broker(self.store, {CODEX: self.adapter}, env={"PATH": os.environ.get("PATH", "")}, auth=lambda p: AuthReading(p, "chatgpt"))

    def running(self):  # type: ignore[no-untyped-def]
        out = self.broker.launch(request("scenario: hang", role="backend-worker"))
        self.assertEqual(out.status, "started", out.reasons)
        tree = self.adapter._runs[out.lease.handle or f"{CODEX}:{out.lease.lease_id}"].tree
        self.addCleanup(tree.close)
        self.addCleanup(tree.terminate, grace=0.2, confirm_within=5)
        end = time.monotonic() + 20
        while not self.pidfile.exists():
            self.assertLess(time.monotonic(), end, "the fake did not start its shell child")
            time.sleep(0.05)
        child = int(self.pidfile.read_text(encoding="utf-8"))
        self.strays.append(child)
        return out.lease.lease_id, tree, child

    @fails_on_macos
    def test_cancelling_a_codex_run_ends_its_shell_child_before_the_slot_is_freed(self) -> None:
        lease_id, _, child = self.running()
        ended = self.broker.cancel(lease_id)
        self.assertTrue(ended.confirmed, ended.detail)
        self.assertTrue(gone(child, 5), "the slot was freed while the shell child still ran")
        self.assertEqual(self.store.held_count("r"), 0)

    def test_a_start_that_cannot_be_confirmed_keeps_the_lease_and_its_slot(self) -> None:
        with mock.patch.object(proctree, "start", side_effect=proctree.StartUnconfirmed("no report")):
            out = self.broker.launch(request("scenario: hang", role="backend-worker"))
        self.assertNotEqual(out.status, "started")
        self.assertEqual(self.store.held_count("r"), 1, "the slot was freed under a client that may be running")

    @fails_on_macos
    def test_a_lost_proof_of_containment_keeps_the_lease_and_its_slot(self) -> None:
        lease_id, tree, child = self.running()
        if WINDOWS:
            with mock.patch.object(proctree._k32, "QueryInformationJobObject", return_value=0):
                ended = self.broker.cancel(lease_id)
        else:
            self.strays.append(getattr(tree, "_client", child))  # the Linux client outlives its supervisor
            tree._proc.kill()  # whatever process this adapter relies on to see the tree is gone
            tree._proc.wait(timeout=10)
            ended = self.broker.cancel(lease_id)
        self.assertFalse(ended.confirmed, ended.detail)
        self.assertEqual(self.store.held_count("r"), 1)


if __name__ == "__main__":
    unittest.main()
