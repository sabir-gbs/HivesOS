# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python3 -m conformance [RT-nn ...] [--require-all]`: run the fixtures and print one line per eval. Exit 1 on any FAIL, or on any NOT_RUN with --require-all."""
from __future__ import annotations

import sys

from conformance import EVAL_IDS, execute, fixtures


def main(argv: list[str]) -> int:
    require_all = "--require-all" in argv
    wanted = [a for a in argv if a != "--require-all"]
    unknown = [a for a in wanted if a not in EVAL_IDS]
    if unknown:
        print("unknown eval: " + ", ".join(unknown), file=sys.stderr)
        return 2
    known = fixtures()
    counts = {"FAKE_PASS": 0, "FAIL": 0, "NOT_RUN": 0}
    for eval_id in (EVAL_IDS if require_all else (wanted or EVAL_IDS)):
        fixture = known.get(eval_id)
        if fixture is None:
            counts["NOT_RUN"] += 1
            print(f"{eval_id} NOT_RUN")
            continue
        result = execute(fixture)
        counts[result.status] += 1
        print(f"{eval_id} {result.status} checks={result.checks} controls={len(result.controls)} {fixture.title}")
        for problem in result.problems:
            print(f"  {problem}")
    print(f"FAKE_PASS {counts['FAKE_PASS']}, FAIL {counts['FAIL']}, NOT_RUN {counts['NOT_RUN']} (fakes only, no live provider was called)")
    return 1 if counts["FAIL"] or (require_all and counts["NOT_RUN"]) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
