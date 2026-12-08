# Evidence: one canonical form, a lock that covers itself last, and a verifier that names every reason

Date: 2026-12-04. Stage S6a, runtime evals RT-10 and RT-11 on fixtures. Code: `hivesos/evidence.py`. Tests: `tests/test_evidence.py`.

## Trap

Four shortcuts make an evidence check look strong while proving little:

- Hash the Python object with `str()` or the default `json.dumps`. Key order, spacing and a float such as `1.0` versus `1` change the bytes, so the same record hashes two ways, and a later Rust version would hash it a third way.
- Lock an eval with a hash that skips a field "that is only text". The skipped field is where a worker weakens the threshold.
- Verify only that each file matches its recorded hash. A manifest and its files can be rewritten together, so a matching hash says the files were not changed after the manifest, not that anyone independent ran the check.
- Stop at the first problem. A verifier that reports one reason hides the second, and the round is reopened without saying why.

## Why the obvious fix was wrong

The spec is explicit: hashes establish integrity, not truth or independence. Integrity needs one canonical byte form. Independence needs a record the broker made of who ran what, which a worker cannot write. So the verifier takes the broker's invocation lists as input and refuses evidence from a worker's own invocation as provisional.

## Working approach

1. `canonical` is sorted keys, no padding, UTF-8, and only strings, integers, booleans, null, lists and objects. A float, a tuple, a set, bytes, a non-string key, a cycle or a structure too deep are refused.
2. An eval's lock is the hash of every field except the lock itself. Any changed, added or removed field breaks it, so a worker cannot change a locked eval and keep the judge's approval.
3. The manifest lists ordered entries (evidence id, eval id, eval hash, invocation id, path, content hash) with the target snapshot and an environment fingerprint. The order is part of the hash.
4. `verify_manifest` recomputes the manifest hash and every artifact hash and returns every reason, sorted and once each: `manifest-hash-mismatch`, `stale-snapshot`, `artifact-missing`, `artifact-tampered`, `artifact-unsafe`, `eval-unlocked`, `eval-changed`, `runner-unknown`, `worker-evidence`, `duplicate-evidence`, or one `malformed:<field>` when the form is wrong. An empty list is the only pass.
5. A path is looked at one component at a time without following links. A link anywhere on it, a name that could leave the root and a file that cannot be read are all `unsafe`, so a manifest cannot point the verifier at a file outside its root even with the right hash.

## Rules that came out of it

- Make a structure refuse what has no single form instead of normalizing it. A rounding rule is a hidden decision.
- A boolean is an integer in Python: `True == 1`. Check the type before the value for a version and a round.
- A cycle needs no code of its own: the recursion limit stops it, and one handler turns that into a refusal. The test for a 20000-deep list proves the handler.
- One reason per rule, not per entry. Two entries from one unknown invocation are one problem.
- A worker's evidence and an unknown runner are different reasons. Do not also report the second when the first applies.

## Proof

- 46 tests in `tests/test_evidence.py`, 716 in all, OK on macOS (3.15).
- Mutation check in a scratch copy: 83 mutants after simplification, all killed. Code that no test could reach was deleted instead of tested: a separate cycle check, `allow_nan`, a second canonical check in the shape test and a type guard on the path.
- Windows reparse points are tested by faking `os.lstat`, since a junction cannot be made portably in a test. The first real Windows run is CI.

## Not done here

- Replaying an eval from the exact candidate with an injected executor, and the rule that a worker's claim of success is never read as a pass (RT-11 first half), come next in S6b.
- The manifest is a plain object with no JSON schema, and the broker's invocation lists are passed in, not read from the store.
