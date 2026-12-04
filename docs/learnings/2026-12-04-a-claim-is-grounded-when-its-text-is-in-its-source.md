# Grounding: a claim is grounded when its text is in the source it cites

Date: 2026-12-04. Stage S6i, runtime eval RT-22 on fixtures. Code: `hivesos/grounding.py`. Tests: `tests/test_grounding.py`.

## Trap

"Cite your sources" is easy to satisfy and hard to trust. A claim can name a real file and still invent what is in it. Five things go wrong:

- A function name, version or quotation looks plausible, is attached to a real file, and is not in it.
- A flag or an endpoint is recalled from memory and then "confirmed" because the same string appears in a local file or a log.
- A hypothesis is written as a fact, with another agent's output as its basis.
- A guess is recorded as a basis ("memory", "the usual default") and nothing happens because it has a basis field.
- A check by substring accepts `parse` inside `parse_name`, or `2.1` inside `2.1.334`, or `.` as any character in a version.

## Why the obvious fix was wrong

Checking that a basis exists checks the form. Section 7.3 asks that the claim be grounded in a recorded source, and a verifier, not the author, decides. The deterministic part of that is whether the claim's text is in what the basis cites. The rest, whether the source means what the claim says, stays with the verifier agent.

## Working approach

1. A claim row has a text, a kind (name, path, flag, endpoint, version, model ID, number, quotation or command), a label (`fact`, `hypothesis` or `unknown`) and its basis. Each basis row names a recorded source: a file with its SHA-256, a command output, an `ApiReference`, a calculation or a quoted user statement.
2. For a fact, the text must be found in the cited source. A quotation is a verbatim substring. Any other text must match on name boundaries, so a name inside a longer name, a version prefix and an unescaped dot do not match. A file is checked against its hash. A user quote must be in the user's text and contain the claim.
3. A flag or an endpoint is grounded only by an `ApiReference` that contains it. A number is grounded only by a reproduced calculation that printed it.
4. A basis of memory, training data, a default or a model's description of itself is not a source. The fact is `needs-evidence` and the guess is recorded as a violation. Another agent's output and a hypothesis are not sources and not violations.
5. A hypothesis needs an eval and never counts as grounded. `unknown` needs nothing and is a valid output.
6. Problems name the claim and what is wrong, sorted and once each. A good source beside a bad one gives the verdict `grounded` and still reports the bad one.

## Rules that came out of it

- Ground a claim by finding its text in the source, not by finding a basis row.
- Match names on boundaries and escape the text. Substring checks on identifiers and versions are wrong in both directions.
- Make the strong sources strong: a flag needs documentation, a number needs a calculation, a file needs its hash.
- Report the exact problem for a single-fault case. A test that checks `assertIn` hides a second, spurious problem.
- Mutants found crashes a bad row could cause: a basis `ref` that is a number, a claim `text` that is a number, a row that is a list of the right names, and a `basis` that is an empty dict. Each is a malformed row now.

## Proof

- 35 tests in `tests/test_grounding.py`: 1124 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 75 of 75 killed.
- RT-22 fixtures: an invented name, version and quotation are `needs-evidence`; a flag recalled from memory is rejected and recorded as a violation, and a flag shown only in a local file is refused until an `ApiReference` contains it; a hypothesis without an eval is a problem and one with an eval never grounds anything; an unknown value is accepted as unknown; every grounded claim cites a basis the verifier resolved.

## Not done here

- The check is textual. It proves the text is in the source, not that the source means what the claim says. A statement of behavior in prose is checked by the verifier agent. Upgrade: a structured excerpt with a location.
- The caller supplies the sources. This module reads, runs and fetches nothing. The API documentation verifier (RT-23) will produce the `ApiReference` pages it takes.
- Nothing calls `check_claims` yet. The audit loop passes the claims and the sources.
