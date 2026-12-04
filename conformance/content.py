# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixture for the content eval: RT-14, a draft with a wrong date, a fake quotation, a numerical error and a valid opinion."""
from __future__ import annotations

import json
import tempfile
import types
from pathlib import Path

from conformance.evidence import _eval
from conformance.runner import Fixture, Impl, Run, variant
from conformance.support import sha
from hivesos.content import claims_to_recheck, remediation_problems
from hivesos.evals import Run as Executed
from hivesos.evals import WorkQueue, replay
from hivesos.figures import Reproduction
from hivesos.grounding import Sources, check_claims
from tests.records import finding_record

PAGE = b"Founded on 2018-03-05. The CEO said: We ship carefully and move fast. Revenue grew 12.5% in 2025.\n"
SOURCES = Sources(files={"page.txt": PAGE}, calculations={"calc-1": Reproduction("reproduced", (), (("growth", "12.5"),), sha(b"the calculation"))})
FILE = {"kind": "file", "ref": "page.txt", "sha256": sha(PAGE)}
CALC = {"kind": "calculation", "ref": "calc-1"}
OPINION = "This was the best-run launch of the year."

DRAFT = f"We were founded on 2019-03-05. The CEO said: We move fast and ship carefully. Revenue grew 18% in 2025. {OPINION}"
FIXED = f"We were founded on 2018-03-05. The CEO said: We ship carefully and move fast. Revenue grew 12.5% in 2025. {OPINION}"


def _row(claim_id: str, text: str, kind: str, label: str = "fact", basis=None):  # type: ignore[no-untyped-def]
    return {"claim_id": claim_id, "text": text, "kind": kind, "label": label, "basis": [] if basis is None else basis, "eval_id": None}


LEDGER = [_row("C-1", "2019-03-05", "date", basis=[FILE]), _row("C-2", "We move fast and ship carefully", "quotation", basis=[FILE]),
          _row("C-3", "18", "number", basis=[CALC]), _row("C-4", OPINION, "statement", "opinion")]
FIXED_LEDGER = [_row("C-1", "2018-03-05", "date", basis=[FILE]), _row("C-2", "We ship carefully and move fast", "quotation", basis=[FILE]),
                _row("C-3", "12.5", "number", basis=[CALC]), LEDGER[3]]


def _rt14(impl: Impl, run: Run) -> None:
    audit = impl.check_claims(LEDGER, SOURCES)
    verdicts = dict(audit.verdicts)
    defects = sorted(claim for claim, verdict in verdicts.items() if verdict == "needs-evidence")
    run.expect("the wrong date, the fake quotation and the wrong figure are flagged", defects, ["C-1", "C-2", "C-3"])
    run.expect("the valid opinion is not a defect", (verdicts["C-4"], [p for p in audit.problems if p.endswith("C-4")]), ("opinion", []))

    evals = {f"ev-{n}": _eval(f"ev-{n}", finding_requirement_ids=[f"F-{n}"], reproducible_steps_or_command=json.dumps(["claimcheck", f"C-{n}"])) for n in (1, 2, 3)}
    approved = {name: record["approval_lock_hash"] for name, record in evals.items()}
    queue = impl.WorkQueue(evals, approved)
    for n, claim in enumerate(defects, 1):
        queue.submit(finding_record(f"F-{n}", eval_ids=[f"ev-{n}"], evidence=f"claim {claim} is not in its source"))
    run.expect("each defect enters the worker queue with its own eval", queue.admitted, ["F-1", "F-2", "F-3"])

    def claimcheck(argv, cwd):  # type: ignore[no-untyped-def]
        """The eval: the claim in this tree's ledger is grounded in its source."""
        rows = json.loads((Path(cwd) / "ledger.json").read_text(encoding="utf-8"))
        got = dict(impl.check_claims([r for r in rows if r["claim_id"] == argv[1]], SOURCES).verdicts)
        return Executed(0 if got.get(argv[1]) == "grounded" else 1, b"checked " + argv[1].encode())

    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        (tree / "ledger.json").write_text(json.dumps(LEDGER), encoding="utf-8", newline="\n")
        before = [impl.replay(evals[f"ev-{n}"], tree, claimcheck, approved_lock=approved[f"ev-{n}"]).status for n in (1, 2, 3)]
        run.expect("each eval fails on the draft as written", before, ["failed"] * 3)
        (tree / "ledger.json").write_text(json.dumps(FIXED_LEDGER), encoding="utf-8", newline="\n")
        after = [impl.replay(evals[f"ev-{n}"], tree, claimcheck, approved_lock=approved[f"ev-{n}"]).status for n in (1, 2, 3)]
        run.expect("and passes on the corrected ledger", after, ["passed"] * 3)

    run.expect("the correction changes the flagged sentences and keeps the voice", impl.remediation_problems(DRAFT, FIXED, {0, 1, 2}), [])
    run.expect("a rewritten opinion is voice drift", impl.remediation_problems(DRAFT, FIXED.replace("best-run", "most impressive"), {0, 1, 2}), ["voice-changed:3"])
    run.expect("an added sentence nobody asked for is refused", impl.remediation_problems(DRAFT, FIXED + " Analysts agree.", {0, 1, 2}), ["unrequested-addition"])

    run.expect("only the corrected claims are checked again, not the opinion", impl.claims_to_recheck(LEDGER, FIXED_LEDGER), ["C-1", "C-2", "C-3"])
    again = impl.check_claims(FIXED_LEDGER, SOURCES)
    run.expect("the updated claim ledger is grounded in the sources", (again.ok, [v for _, v in again.verdicts]), (True, ["grounded", "grounded", "grounded", "opinion"]))
    sneaked = [*FIXED_LEDGER, _row("C-5", "40", "number", basis=[FILE])]
    run.expect("a claim the fix introduced is checked and found unsupported", (impl.claims_to_recheck(FIXED_LEDGER, sneaked), dict(impl.check_claims(sneaked, SOURCES).verdicts)["C-5"]), (["C-5"], "needs-evidence"))


def _skipping(kind: str):  # type: ignore[no-untyped-def]
    """check_claims that takes every claim of this kind on trust."""
    return lambda rows, sources: check_claims([{**r, "kind": "statement", "label": "opinion", "basis": []} if r["kind"] == kind else r for r in rows], sources)


def _flags_opinions(rows, sources):  # type: ignore[no-untyped-def]
    return check_claims([{**r, "kind": "identifier", "label": "fact", "basis": []} if r["label"] == "opinion" else r for r in rows], sources)


_CONTENT = types.SimpleNamespace(check_claims=check_claims, claims_to_recheck=claims_to_recheck, remediation_problems=remediation_problems, WorkQueue=WorkQueue, replay=replay)
RT14 = Fixture("RT-14", "a draft with a wrong date, a fake quotation, a numerical error and a valid opinion", _rt14, _CONTENT, {
    "a wrong date is taken on trust": variant(_CONTENT, check_claims=_skipping("date")),
    "a fake quotation is taken on trust": variant(_CONTENT, check_claims=_skipping("quotation")),
    "a wrong figure is taken on trust": variant(_CONTENT, check_claims=_skipping("number")),
    "a valid opinion is flagged as a defect": variant(_CONTENT, check_claims=_flags_opinions),
    "voice drift goes unnoticed": variant(_CONTENT, remediation_problems=lambda before, after, flagged: []),
    "a changed claim keeps its earlier check": variant(_CONTENT, claims_to_recheck=lambda before, after: []),
})

FIXTURES = (RT14,)
