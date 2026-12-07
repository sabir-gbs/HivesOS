# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python3 -m conformance [RT-nn ...] [--require-all] [--json PATH]`: run the fixtures and print one line per eval. Exit 1 on any FAIL, on any NOT_RUN
with --require-all, or when the source tree changed during the run. --json also writes the sealed report of conformance/report.py to PATH, which must
be a new file or a plain file outside the repository or under its ignored generated/ directory, so the report can never replace a source file
or follow a link. Each failure prints as the report's fixed code, never a value the fixture produced."""
from __future__ import annotations

import sys
from pathlib import Path

from conformance import EVAL_IDS, execute, fixtures, report
from conformance.support import ROOT


def main(argv: list[str]) -> int:
    args = list(argv)
    out = None
    if "--json" in args:
        at = args.index("--json")
        if at + 1 >= len(args) or args[at + 1].startswith("-"):
            print("--json needs a path", file=sys.stderr)
            return 2
        out = report.output_path(args.pop(at + 1), ROOT)
        args.pop(at)
        if out is None:
            print("--json must name a new file outside the repository or under generated/, not a link or a directory", file=sys.stderr)
            return 2
    require_all = "--require-all" in args
    wanted = [a for a in args if a != "--require-all"]
    unknown = [a for a in wanted if a not in EVAL_IDS]
    if unknown:
        print("unknown eval: " + ", ".join(unknown), file=sys.stderr)
        return 2
    before = None
    if out is not None:
        try:
            before = report.tree(ROOT)
        except ValueError as err:
            print(err, file=sys.stderr)
            return 2
    known = fixtures()
    evals = []
    for eval_id in (EVAL_IDS if require_all else (wanted or EVAL_IDS)):
        fixture = known.get(eval_id)
        if fixture is None:
            evals.append(report.not_run(eval_id))
            print(f"{eval_id} NOT_RUN")
            continue
        result = execute(fixture)
        row = report.entry(fixture, result)
        evals.append(row)
        print(f"{eval_id} {result.status} checks={result.checks} controls={len(result.controls)} {fixture.title}")
        for problem in row["problems"]:
            print(f"  {problem}")
    counts = report.tally(evals)
    print(f"FAKE_PASS {counts['FAKE_PASS']}, FAIL {counts['FAIL']}, NOT_RUN {counts['NOT_RUN']} (fakes only, no live provider was called)")
    problems: list[str] = []
    if out is not None and before is not None:
        try:
            after = report.tree(ROOT)
        except ValueError:
            after = None
        doc = report.build(evals, snapshot=before, after=after, arguments=args)  # without the output path, which may name a home directory
        try:
            report.write(doc, out)
        except OSError as err:  # named by kind only: its message carries the path
            print(f"cannot write the report: {type(err).__name__}", file=sys.stderr)
            return 2
        problems = doc["problems"]
        print(f"report {doc['report_sha256']} snapshot {before['sha256']}" + "".join(f"\n  {p}" for p in problems))
    return report.exit_status(counts, args, problems)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
