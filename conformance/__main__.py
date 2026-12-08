# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python3 -m conformance [RT-nn ...] [--require-all] [--json -]`: run the fixtures and print one line per eval. Exit 1 on any FAIL, on any NOT_RUN
with --require-all, or when the source tree changed during the run. --json - also prints the sealed report of conformance/report.py to stdout and
moves the progress lines to stderr. The command writes no report file: redirect stdout to a file outside the checkout. Each failure and each refusal
prints as a fixed code, never a value the fixture produced or the command was given. What the code under test prints is discarded.

A release run, --require-all with --json -, is refused unless Python was started with -B -E -S, with no pycache prefix, and the tree holds no compiled
file: the tree hash skips bytecode, and Python may run it in place of the hashed source. The code under test is not sandboxed."""
from __future__ import annotations

import sys
from typing import TextIO

from conformance import EVAL_IDS, execute, fixtures, report
from conformance.support import ROOT, sha


def main(argv: list[str], console: TextIO | None = None, errors: TextIO | None = None) -> int:
    console, errors = console or sys.stdout, errors or sys.stderr
    args = list(argv)
    sealed = None  # where the report goes when asked for
    if "--json" in args:
        at = args.index("--json")
        if args[at + 1:at + 2] != ["-"]:
            print("report-stdout-required", file=errors)
            return 2
        del args[at:at + 2]
        sealed, console = console, errors
    require_all = "--require-all" in args
    wanted = [a for a in args if a != "--require-all"]
    unknown = [a for a in wanted if a not in EVAL_IDS]
    if unknown:
        print("unknown-eval", file=errors)  # not the arguments themselves: a wrapper may pass them, and stderr may be kept
        return 2
    refusal = report.release_refusal(ROOT) if sealed is not None and require_all else None
    if refusal:
        print(refusal, file=errors)
        return 2
    before = None
    if sealed is not None:
        try:
            before = report.tree(ROOT)
        except ValueError:  # its message names the files
            print("snapshot-unbindable", file=errors)
            return 2
    known = fixtures()
    evals = []
    for eval_id in (EVAL_IDS if require_all else (wanted or EVAL_IDS)):
        fixture = known.get(eval_id)
        if fixture is None:
            evals.append(report.not_run(eval_id))
            print(f"{eval_id} NOT_RUN", file=console)
            continue
        result = execute(fixture)
        row = report.entry(fixture, result)
        evals.append(row)
        print(f"{eval_id} {result.status} checks={result.checks} controls={len(result.controls)} {fixture.title}", file=console)
        for problem in row["problems"]:
            print(f"  {problem}", file=console)
    counts = report.tally(evals)
    print(f"FAKE_PASS {counts['FAKE_PASS']}, FAIL {counts['FAIL']}, NOT_RUN {counts['NOT_RUN']} (fakes only, no live provider was called)", file=console)
    problems: list[str] = []
    if sealed is not None and before is not None:
        try:
            after = report.tree(ROOT)
        except ValueError:
            after = None
        doc = report.build(evals, snapshot=before, after=after, arguments=args)
        text = report.render(doc)
        try:
            sealed.write(text)
            sealed.flush()
        except OSError as err:  # named by kind only: its message may carry a path
            print(f"cannot write the report: {report.error_kind(err)}", file=errors)
            return 2
        problems = doc["problems"]
        print(f"report {doc['report_sha256']} snapshot {before['sha256']} file-sha256 {sha(text.encode('ascii'))}"
              + "".join(f"\n  {p}" for p in problems), file=console)
    return report.exit_status(counts, args, problems)


def cli() -> int:
    """The command as run: its own lines on the real stdout and stderr, anything else discarded."""
    with report.quiet() as (console, errors):
        return report.guarded(lambda: main(sys.argv[1:], console, errors), errors)


if __name__ == "__main__":
    sys.exit(cli())
