# External API calls: an ApiReference is verified by fetching the page again

Date: 2026-12-04. Stage S6j, runtime eval RT-23 on fixtures. Code: `hivesos/apiref.py`. Tests: `tests/test_apiref.py`.

## Trap

A recorded reference looks like proof: a URL, a time and a hash. It proves only that the agent wrote them down. Six things go wrong:

- A parameter was renamed on the live page, and the record, read earlier or from memory, still shows the old name.
- A page the agent read last week, or a cache, stands in for a fresh read, with a recent-looking timestamp.
- The agent checks one call and makes another.
- The page does not describe the call, and the call goes ahead because nothing blocked it.
- The page cannot be reached and a side-effecting call goes ahead because "the docs are down".
- The page carries text that reads like an instruction, and an agent that treats documentation as instructions obeys it.

## Why the obvious fix was wrong

Section 7.4 item 7 asks for an independent check: a verifier fetches the cited page again, recomputes the hash and checks that the call matches. Trusting the record, or trusting the agent's own fetch, makes the author the verifier.

## Working approach

1. `verify_reference` takes the record, a fetcher the caller supplies, the task's start time, the official hosts and whether the call has side effects. It never raises for a bad record or a failing fetcher.
2. Rejected, with no fetch where possible: no reference at all, a record that is not an `ApiReference`, a malformed parameter list or call, a call made that differs from the call planned, a URL that is not https on an official host without credentials or an odd port, and a record read before the task started.
3. The fetch must be fresh. A reply with a timestamp before the task started, or a malformed one, is `stale-fetch`. A body whose hash is not the recorded one is `content-changed`.
4. The page is read as text and compared on name boundaries. The endpoint, method or flag must be on it, every planned parameter must be on it, and every required field must be planned. A missing parameter or required field `differs`, and the call does not run: the call is changed and checked again, never the record. An endpoint the page does not describe is `unverified`. An unreachable page is `unavailable`.
5. `unverified` and `unavailable` let a read-only call proceed and keep it unverified. A side effect runs only with the owner's recorded exception.
6. A record whose own verdict disagrees with the verifier's is `rejected`. A record that says `matches` for an unreachable page is one.
7. Text on the page that looks like an instruction is listed in `notes` and nothing else. Nothing in the module executes anything.

## Rules that came out of it

- Verify a reference by fetching it again and recomputing the hash. Never accept the record's own words or the agent's own fetch.
- A stale or cached copy is a rejection, whether the record or the fetch carries the old time.
- Unknown is not permission. Unverified and unavailable allow only read-only discovery, and an owner exception is explicit and recorded.
- Change the call, never the record.
- Treat the page as data: list what looks like an instruction and act on none of it.
- Mutants found crashes a hostile record or fetcher could cause: a list where a dict was expected, a non-bytes body, a timestamp that is not text, and a URL with no host. Each is a rejection or an unreachable page now.
- Mutants found redundant code, now deleted: a second `.lower()` on a host the URL parser already lowers, a password check after the username check, and a `None` check before a membership test.

## Proof

- 39 tests in `tests/test_apiref.py`: 1163 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 86 of 86 killed.
- RT-23 fixtures, served from a local stand-in for an official site: a renamed parameter is found and blocks the call, then the corrected call matches; an undocumented call is unverified and blocked for a side effect; unreachable documentation blocks a side effect and allows read-only discovery; an embedded instruction is logged and ignored; a call with no reference and a page older than the task start are rejected; the hash is reproduced by a second fetch.

## Not done here

- The 36 records in `docs/api-references/` describe their parameters in prose. They need the JSON form before this module can verify them.
- The fetcher is injected. A real one belongs to the adapters and the web tools.
- The match is textual. The verifier agent reads the enums and constraints. The embedded-instruction patterns are a short list, and the rule that matters holds because the module only reads the page.
- The release receipt does not list the API references yet (URL, retrieval time and hash).
