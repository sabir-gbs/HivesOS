# Admission: the lock a worker carries is not the lock the judge approved

Date: 2026-12-04. Stage S6b, runtime evals RT-10 and RT-11 on fixtures. Code: `hivesos/evals.py`. Tests: `tests/test_evals.py`, fixtures in `tests/records.py`.

## Trap

Locking an eval with a hash looks like tamper protection. It is not, when the check is "does the record's lock match its content". A worker that weakens a threshold can compute the new hash and write it into the record. The record is then valid against its schema, its lock matches its content, and it is still not what the judge approved.

Three related shortcuts have the same shape:

- Treat a worker's claim of success as evidence, then compare it with a replay "if there is time". The claim must never be an input to the verdict, only a thing to contradict.
- Accept evidence because its hash matches a manifest. A stale record from an older snapshot has a perfectly good hash.
- Trust an eval because it passes. An eval that also passes a known-bad implementation gates nothing.

## Why the obvious fix was wrong

Integrity checks answer "was this changed since it was written". Admission needs "is this what was approved". The approval is a separate record: the lock hash the judge signed for each eval id. A finding enters the worker queue only when the eval it names carries exactly that hash.

## Working approach

1. `admit` returns every reason a finding may not enter, sorted and once each. It needs: a valid finding record, disposition `approved`, at least one eval, every named eval a valid record with a matching lock, approved by the judge under the same hash, bound to this finding, and at least one mandatory.
2. `WorkQueue` is the only way in. A rejection is kept and sent to a log callback under the finding id, or `<unknown>` when the id is not a valid id, so untrusted text never reaches the log.
3. `replay` runs only the approved eval's own command, a JSON list of arguments, through an executor the caller supplies, from the candidate. It never builds a shell string and never reads a command from a finding, a log or evidence. An eval it cannot run mechanically is `unverified`.
4. `soundness` runs the eval against a known-good and a known-bad tree. It must pass the first and fail the second. The two trees must differ, by real path.
5. `assess` compares a claim with an independent replay on the exact snapshot. The eval counts as passed only when the replay passed, the claim says pass, the evidence is for this eval and this snapshot in both snapshot fields, and the manifest has no problem. A claim that disagrees with the replay, in either direction, is a disagreement and not a pass.

## Rules that came out of it

- Keep the approved lock outside the record being checked. The caller passes it in.
- Fail closed on the executor: an exception, a wrong type, a missing exit status, a boolean and a string are all `unverified`, never a pass and never a crash.
- Order reasons deterministically. A set has no stable order, so build the list in a fixed order and sort it, or a mutant that drops `sorted` survives by luck.
- Delete a guard that a stronger one already makes redundant, and say so. `re.match` already anchors at the start, and a dedupe of eval ids changed nothing.
- A fixture that lets one eval serve several findings must bind it to all of them. The first version of the queue test did not, and the admission code was right to refuse it.

## Proof

- 59 tests in `tests/test_evals.py`, 775 in all, OK on macOS (3.15).
- Mutation check in a scratch copy: 93 mutants, all killed. Three redundant mutants were removed with the code they targeted.
- Instructions planted in a finding and in evidence text change nothing: the executor is never called by `admit` or `assess`, and `replay` runs only the locked argument list.

## Not done here

- No executor is built. The eval-executor role started through the broker supplies one, and a fixture supplies a fake. Only an exit status is compared, so an eval that needs output patterns or tolerances stays `unverified`.
- The rejection log is a list and a callback. Writing it to the store as a note, closing a round and the release gate come next (S6c).
