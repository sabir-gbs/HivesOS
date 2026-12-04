# A cached auth reading must not cache a failure to read

Date: 2026-12-04. Plan item H2. Code: `hivesos.auth.session_reader`. Tests: `SessionReaderTests` in `tests/test_auth.py`.

## Trap

The broker asks for a provider's auth reading at every launch. Running `claude auth status` per launch costs a process start each time, so the reading has to be cached. The obvious cache stores whatever the first call gave, including an exception turned into "unreadable", or a shared dictionary that outlives the session.

## Why the obvious fix was wrong

- Caching the result of a reader that raised would make one transient failure block every launch until restart, with no second try. The broker already turns a raise into `auth-mode:<provider>:unreadable` for that launch, so the cache adds nothing by keeping it.
- A cache shared across sessions (a module-level dictionary or a default argument) would let one session's `claude.ai` reading approve the next session after a login change.

## Working approach

One closure per session holds a dictionary. A provider is read on its first launch, only a returned reading is kept, and a raise keeps nothing. A missing client path or an unknown provider gives a fixed `unreadable` reading and starts no process. The cache lives exactly as long as the reader the caller builds for the session.

## Proof

- `python3 -m unittest tests.test_auth` passes, including a broker test: three launches blocked on `api_key` in one session, three started on `claude.ai` in the next, one status call per session.
- Twelve mutants (no cache, a shared cache, swapped readers, a dropped project directory, platform or home, a missing path still read, an unknown provider read as ok) are all killed.

## Reusable rules

- Cache a value, never a failure to get it, when the failure is already handled at the point of use.
- Scope a cache to the object whose lifetime is the policy (here the session), not to the module.
- A per-session cache means a change inside the session is seen only by the next one. Write that limit down as a `shortcut:` with its upgrade.
