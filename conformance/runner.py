# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conformance runner: a runtime acceptance eval is a scenario run against the real code and again against code with one planted fault.

A scenario takes `impl`, a namespace holding the functions under test, and a `Run` to record what it checks. The eval is `FAKE_PASS` only when
the scenario passes against the real code, checks at least one thing, and fails against every sabotaged variant. A fixture that no planted fault can
fail proves nothing, so a missing negative control is a failure, and so is a planted fault that only crashes the scenario. A run past the time limit
never completed and gives `NOT_RUN`, unless a completed check of the same eval failed, which gives `FAIL`. `FAKE_PASS` means passed on fakes. It is never a live pass (HIVESOS.md section 13).
"""
from __future__ import annotations

import contextlib
import threading
import types
from dataclasses import dataclass
from typing import Callable, Mapping

Impl = types.SimpleNamespace


def variant(impl: Impl, **wrong: object) -> Impl:
    """A copy of `impl` with the named functions replaced by wrong ones."""
    return types.SimpleNamespace(**{**vars(impl), **wrong})


def _label(name: str) -> str:
    """A check's name must never read as one of the runner's own failure kinds."""
    return f"check {name}" if name.startswith(("error:", "timeout:")) else name


class Run:
    """What a scenario records: the checks that held and the failures."""

    def __init__(self) -> None:
        self.checks: list[str] = []
        self.failures: list[str] = []
        self.timed_out = False  # set only by the runner, never by a check's label

    def expect(self, name: str, got: object, want: object) -> None:
        name = _label(name)
        if got == want:
            self.checks.append(name)
        else:
            self.failures.append(name)  # recorded before the values are formatted, which may raise or never return
            self.failures[-1] = f"{name}: got {got!r}, want {want!r}"

    def ok(self, name: str, condition: object) -> None:
        (self.checks if condition else self.failures).append(_label(name))


@dataclass(frozen=True)
class Fixture:
    eval_id: str
    title: str
    scenario: Callable[[Impl, Run], None]
    impl: Impl
    sabotage: Mapping[str, Impl]  # a name for each planted fault, and the code with that fault


@dataclass(frozen=True)
class Result:
    eval_id: str
    status: str  # FAKE_PASS, FAIL, or NOT_RUN when a run timed out and nothing else failed
    checks: int  # what the scenario checked against the real code
    controls: tuple[str, ...]  # the planted faults the scenario caught
    problems: tuple[str, ...]  # why the eval failed, empty on FAKE_PASS


TIMEOUT = 60.0  # seconds per scenario run; the slowest run in the suite measured 3.7 s on 2026-12-04


def _play(fixture: Fixture, impl: Impl, timeout: float) -> Run:
    run = Run()
    escaped: list[BaseException] = []

    def play() -> None:
        try:
            fixture.scenario(impl, run)
        except SystemExit:  # code under test that exits has crashed the scenario: the run goes on, so later evals are never silently unrun
            run.failures.append("error: SystemExit")
        except Exception as err:  # a scenario that crashes has not passed
            run.failures.append("error: (unreadable)")  # first, and fixed: naming or printing the crash may raise or never return
            with contextlib.suppress(BaseException):
                name = type.__dict__["__name__"].__get__(type(err))  # the real name: a metaclass cannot override this read
                run.failures[-1] = f"error: {name}: (unreadable message)"
                run.failures[-1] = f"error: {name}: {err}"
        except BaseException as err:  # KeyboardInterrupt and the like still stop the whole run, as before the thread
            escaped.append(err)

    # shortcut: a scenario past its limit cannot be killed and runs on as a daemon thread until the process exits, upgrade: run each scenario in a child process
    worker = threading.Thread(target=play, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():  # its passed checks are still changing and prove nothing, but a check that already failed has completed
        late = Run()
        late.failures = [*run.failures, f"timeout: still running after {timeout} s"]
        late.timed_out = True
        return late
    if escaped:
        raise escaped[0]
    return run


def execute(fixture: Fixture, timeout: float = TIMEOUT) -> Result:
    real = _play(fixture, fixture.impl, timeout)
    if real.timed_out:
        return Result(fixture.eval_id, "FAIL" if len(real.failures) > 1 else "NOT_RUN", 0, (),  # more than the timeout itself: a check failed first
                      tuple(f"real: {message}" for message in real.failures))
    problems = [f"real: {failure}" for failure in real.failures]
    if not real.checks:
        problems.append("no-checks")
    if not fixture.sabotage:
        problems.append("no-negative-control")
    caught: list[str] = []
    timeouts: list[str] = []
    for name, bad in sorted(fixture.sabotage.items()):
        control = _play(fixture, bad, timeout)
        failures = control.failures
        if control.timed_out:  # a planted fault that hangs was neither caught nor missed: keep checking the others
            timeouts.append(f"control-timed-out: {name}")
        elif not failures:
            problems.append(f"control-not-detected: {name}")
        elif all(f.startswith("error:") for f in failures):  # a typo in a planted fault crashes the scenario too, and proves nothing
            problems.append(f"control-crashed: {name}")
        else:
            caught.append(name)
    status = "FAIL" if problems else "NOT_RUN" if timeouts else "FAKE_PASS"
    return Result(fixture.eval_id, status, len(real.checks), tuple(caught),
                  tuple(problems + timeouts))
