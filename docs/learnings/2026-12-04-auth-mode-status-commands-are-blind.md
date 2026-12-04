# The status commands cannot see the credentials that bill an API account

Date: 2026-12-04. Context: reading the auth mode of `claude` and `codex` (`hivesos/auth.py`), and re-reading the live credential documentation for the variable list in `hivesos/argv.py`.

## Trap

The plan was to run `claude auth status` and `codex login status`, accept the subscription answer, and call the provider's auth mode "read". Two observations on the installed clients showed that this would pass launches that bill an API account:

- `claude auth status` reports `claude.ai` with `CLAUDE_CODE_USE_BEDROCK` set. A dummy `ANTHROPIC_API_KEY` reports `api_key`, and a dummy `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN` reports `oauth_token`, but a cloud provider switch is invisible.
- `codex login status` prints `Logged in using ChatGPT` with a dummy `OPENAI_API_KEY` or `CODEX_API_KEY` set. A dummy `CODEX_ACCESS_TOKEN` made the client itself fail while decoding it, so it reads that variable directly, and the earlier list did not strip it.

The variable list had drifted too. It was read on 2026-12-02 and held 8 credential and routing names. The live pages two days later named 21 more (Microsoft Foundry, Bedrock mantle and bearer key, Anthropic profile and federation, both Claude OAuth tokens, the cloud endpoint overrides), and the authentication page showed that an expired subscription login can fall back to a saved profile billed to an API organization.

## Why the obvious fix was wrong

- Trusting the mode alone is blind to the environment. The environment check and the stripped child environment are the real guard for keys, tokens and provider switches. The mode only adds what the environment cannot show: a stored API key, an `apiKeyHelper`, a signed-out client.
- `codex login status` has no documented output format. Matching on "contains ChatGPT" would accept `Logged in using ChatGPT (workload identity)` or a future line that carries a masked key. Only the exact observed line counts, and anything else blocks.
- A shape check on stored reasons (letters, digits, a length cap) accepted a secret-looking word. The first test of that gate failed for exactly this reason. The gate now accepts only the words the module can produce.
- Reading the settings and config files looks like scope creep, but a settings `env` block overwrites the shell, so `ANTHROPIC_BASE_URL` in a settings file reroutes a child whose environment was clean.

## Working approach

- Read the live pages first and record each in an ApiReference with its hash. Keep what the docs say apart from what a command printed on this machine, and say which is which in the record.
- Probe the real client with a dummy value, one variable at a time, and print only the mode field. Never print the status JSON: it holds an email address and organization names.
- Run the status command under the stripped child environment, so it reports what a child would use.
- Fail closed everywhere: a non-zero exit that disagrees with the method, an unlisted method, a wording that is not the observed line, a settings file that will not parse and a profile directory that cannot be listed all block.
- Keep only fixed words. A reason is a documented mode word, a config key name from a short list, or `env:` plus a name from `hivesos/argv.py`. The broker stores a reason only if the module that produces reasons says it is one of its own.
- Never open `auth.json` or a profile file. A test spies on `open` to prove it.

## Proof

Numbers are in the commit and the changelog. The mutation runs killed every non-equivalent mutant of `auth.py`, the broker gate and the argument builders. One mutant hangs the runner by design and counts as detected. The canonical secret scan flagged a dummy `sk-` fixture in the first draft of the tests, so the fixture was renamed.

## Reusable rules

- A status command shows what the client chose, not what the environment could still do. Guard the inputs as well as reading the result.
- When a CLI has no documented output format, accept the exact line you observed, record the client version, and treat every other line as a block.
- Validate stored text against the vocabulary of the code that produces it, not against a pattern.
- Re-read the live documentation each time a list is relied on for safety. A list read two days ago was already short by three quarters.
- Observation and documentation are different sources. Record both, and label each.
