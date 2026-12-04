# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conformance runner: a runtime acceptance eval is a scenario run against the real code and again against code with one planted fault.

A scenario takes `impl`, a namespace holding the functions under test, and a `Run` to record what it checks. The eval is `FAKE_PASS` only when
the scenario passes against the real code, checks at least one thing, and fails against every sabotaged variant. A fixture that no planted fault can
fail proves nothing, so a missing negative control is a failure, and so is a planted fault that only crashes the scenario or runs past the time limit. `FAKE_PASS` means passed on fakes. It is never a live pass (HIVESOS.md section 13).
"""
from __future__ import annotations

import threading
import types
from dataclasses import dataclass
from typing import Callable, Mapping

Impl = types.SimpleNamespace


def variant(impl: Impl, **wrong: object) -> Impl:
    """A copy of `impl` with the named functions replaced by wrong ones."""
    return types.SimpleNamespace(**{**vars(impl), **wrong})


class Run:
    """What a scenario records: the checks that held and the failures."""

    def __init__(self) -> None:
        self.checks: list[str] = []
        self.failures: list[str] = []

    def expect(self, name: str, got: object, want: object) -> None:
        if got == want:
            self.checks.append(name)
        else:
            self.failures.append(f"{name}: got {got!r}, want {want!r}")

    def ok(self, name: str, condition: object) -> None:
        (self.checks if condition else self.failures).append(name)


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
    status: str  # FAKE_PASS or FAIL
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
        except Exception as err:  # a scenario that crashes has not passed
            run.failures.append(f"error: {type(err).__name__}: {err}")
        except BaseException as err:  # SystemExit and the like still stop the whole run, as before the thread
            escaped.append(err)

    # shortcut: a scenario past its limit cannot be killed and runs on as a daemon thread until the process exits, upgrade: run each scenario in a child process
    worker = threading.Thread(target=play, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():  # what it recorded so far is still changing and proves nothing
        late = Run()
        late.failures.append(f"timeout: still running after {timeout} s")
        return late
    if escaped:
        raise escaped[0]
    return run


def execute(fixture: Fixture, timeout: float = TIMEOUT) -> Result:
    real = _play(fixture, fixture.impl, timeout)
    problems = [f"real: {failure}" for failure in real.failures]
    if not real.checks:
        problems.append("no-checks")
    if not fixture.sabotage:
        problems.append("no-negative-control")
    caught = []
    for name, bad in sorted(fixture.sabotage.items()):
        failures = _play(fixture, bad, timeout).failures
        if not failures:
            problems.append(f"control-not-detected: {name}")
        elif any(f.startswith("timeout:") for f in failures):  # a planted fault that hangs was not caught by a named check
            problems.append(f"control-timed-out: {name}")
        elif all(f.startswith("error:") for f in failures):  # a typo in a planted fault crashes the scenario too, and proves nothing
            problems.append(f"control-crashed: {name}")
        else:
            caught.append(name)
    return Result(fixture.eval_id, "FAIL" if problems else "FAKE_PASS", len(real.checks), tuple(caught), tuple(problems))
