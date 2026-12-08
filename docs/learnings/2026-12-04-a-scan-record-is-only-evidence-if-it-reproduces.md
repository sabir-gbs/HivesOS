# Scan before change: a scan record is evidence only if it reproduces

Date: 2026-12-04. Stage S6f, runtime eval RT-25 on fixtures. Code: `hivesos/scan.py`. Tests: `tests/test_scan.py`.

## Trap

"Read first" looks like a promise a worker makes. A record that lists files, searches and a reach list proves nothing by itself. Five things go wrong:

- A worker edits a file and writes the record afterwards, or never. Nothing in the diff says which came first.
- The record lists a search with a result count the worker never ran, or ran on a different tree. The numbers look plausible.
- The record is correct and the change is not: it touches a path that is not on the reach list, or leaves a reach-list path alone and nobody says why. The caller and the test are the usual victims.
- A worker amends the reach list after the check to make an outside path look planned.
- A check that crashes on a malformed record lets a bad record through as "no problem found".

## Why the obvious fix was wrong

Reading the record and trusting it makes the record the evidence. Section 7.6 makes the verifier the evidence: it reruns the searches, checks every hash against the base snapshot and compares the record with the diff. A model never decides whether a scan was done.

## Working approach

1. `verify(scan, files, patch, work_package=...)` takes the base tree as bytes and the change as a `Patch`. No record is `rejected`. A malformed record is `invalid` and never raises.
2. Reproduction comes first. The base snapshot digest, the work package, each file hash and each search (count and result hash, rerun by `run_search`) must match. Any mismatch is `invalid`, and the comparison is not made.
3. A search is a regular expression over the lines of text files whose names match a glob. Its hits are `name:line` in name and line order, hashed after joining with newlines. The same bytes give the same hash on every platform.
4. The comparison is by path. A changed path outside the reach list is `outside`. A reach-list path that is unchanged with no recorded reason is `unchanged-unexplained`. A changed reach-list file that exists at the base and was never read is `unread`. Any of these is `needs-evidence`.
5. An amendment adds a path to the reach list (`reach`) or gives the reason a reach-list path stays unchanged (`unchanged`). Old amendments are kept. A reach amendment does not explain why its own path is unchanged.
6. A verdict carries the SHA-256 of the exact record it judged. `verdict_matches` is false for any later edit, so an amendment after acceptance voids the acceptance.

## Rules that came out of it

- A record that supports a decision must be reproducible by code from named inputs. Hash the exact record into the verdict.
- Check reproduction before comparison, so a bad record never gets a clean comparison.
- Report every reason, sorted and once each. Build the list in a fixed order, then test the order.
- A malformed record is a finding, not an exception. Validate shape first and report the field.
- Compare names exactly. A path in another case is outside the reach list: this refuses more, never less.
- Mutants found redundant code, now deleted: a hash-is-none check and a dict check in front of a comparison that already fails, a kind filter on a union that already holds the same paths, and a `sorted` over a list built in order.

## Proof

- 46 tests in `tests/test_scan.py`: 1000 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 93 of 93 killed. Five more were removed or set aside: four redundant pieces deleted (two guards in `verdict_matches`, a kind filter and a `sorted`) and one `set` around hits that are already unique, shown equivalent.
- RT-25 fixtures: an edit with no record is `rejected`. A non-reproducing record is `invalid`. An outside path and an unexplained unchanged path are `needs-evidence`. A caller and a test on the reach list are caught when left unchanged. An extra file is `outside`. A valid minimal change is `accepted` with the comparison recorded. A patch made by the workspace module on a real temporary tree verifies.

## Not done here

- Nothing calls `verify` yet. The broker or the audit loop passes the record, the base tree and the patch.
- The comparison is by path. An unrequested extra feature inside a reach-listed file is left to the auditors. Upgrade: record changed functions in the reach list and compare at that level.
- The base tree is held in memory as bytes. A large repository needs on-demand reading from a materialized base.
