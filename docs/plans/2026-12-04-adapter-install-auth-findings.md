# Findings for the provider adapters, the skill install and the auth sources

Date: 2026-12-04. Read live from the official documentation by three research workers (Claude Opus 5.5 subagents under the Claude Code subscription login, no model session started, no API key). Each page was fetched with `curl -sL` and hashed with SHA-256. The parent re-fetched a sample of the pages below, and each hash matched and each quoted sentence was on the page. These are findings, not ApiReference records: each call still needs its own record, read live in the task that writes it (HIVESOS.md section 7.4).

Installed clients at the time: Claude Code 2.1.336, Codex CLI 0.174.0.

## Pages

| Page | SHA-256 (first 12) | Re-checked by the parent |
|---|---|---|
| https://code.claude.com/docs/en/headless.md | 0375c72d23dd | yes |
| https://code.claude.com/docs/en/sessions.md | b0483b7d3c78 | yes |
| https://code.claude.com/docs/en/cli-reference.md | 500e4512f1a6 | matches `claude-code-auth-status.json` |
| https://code.claude.com/docs/en/errors.md | 572c071cdfd2 | no |
| https://code.claude.com/docs/en/model-config.md | 36a56a7914af | no |
| https://code.claude.com/docs/en/plugins/cli-reference.md | 7055349473d0 | yes |
| https://code.claude.com/docs/en/managed-settings.md | 9438799ca91f | yes |
| https://code.claude.com/docs/en/settings-reference.md | 3656b3e713b2 | no |
| https://platform.claude.com/docs/en/manage-claude/wif-reference.md | 8f5297b34b07 | yes |
| https://developers.openai.com/codex/non-interactive-mode | fdeaf2ce3f68 | no |
| https://developers.openai.com/codex/config-advanced.md | ce9d57c57d7d | yes |
| https://developers.openai.com/codex/enterprise/managed-configuration.md | ef429558701f | no |
| https://developers.openai.com/codex/skills.md | 95b5ef4d0581 | no |

## Claude Code adapter (plan item H1)

- Output: `--output-format json` or `stream-json` (with `--verbose`). Every result carries `session_id`, `subtype`, `is_error`, `num_turns` and `usage`; `result` only on `subtype: success`.
- The `system/init` event carries `session_id`, `model` and `permissionMode`. It omits the effort, and an unsupported effort is lowered without notice, so the effective effort cannot be read from the stream. A fallback can change the model mid-session (`model_refusal_fallback` event).
- Resume: `claude -p --resume <id>`, `--fork-session` for a new id. `hivesos/argv.py` adds `--no-session-persistence` unless `persist_session=True`, so a resumable run must set it.
- Failure kinds: `error_max_turns` subtype with a non-zero exit; `authentication_failed`; `rate_limit` and a `rate_limit_event` with `status: rejected`. The subtype and exit code of a usage-limit stop in `-p` are unknown.
- Exit codes: 0 on success, non-zero on failure, 143 on SIGTERM. SIGINT ends the turn first; its exit code is unknown. On SIGTERM Claude Code ends the process tree of any Bash command still running.
- `--max-turns` is in the online reference but not in the 2.1.336 help. Needs a live check before use.

## Codex adapter (plan item H1)

- `codex exec --json` prints one JSON object per line: `thread.started` (`thread_id`), `turn.started`, `turn.completed` (`usage`), `turn.failed` (`error.message`), `item.*` and `error`. An `error` event alone does not mean the run failed (it is also sent while the service retries).
- No event reports the model or effort actually used. A service reroute shows as an error item `model rerouted: A -> B`.
- Resume: `codex exec [flags] resume <SESSION_ID>`. `--sandbox` and `-C` go before `resume`. Sessions live under `$CODEX_HOME/sessions/`. `hivesos/argv.py` defaults `ephemeral=True`, which writes no session file, so those runs cannot be resumed.
- Failure kinds: in exec output a rate limit, a usage limit and an auth failure all look alike (message text and exit 1), per the source at tag `rust-v0.174.0`. The docs do not define them for exec.
- Approval policy has no flag in 0.174.0 help: set `-c approval_policy="never"`. `argv.py` does not set it today.
- Stop: SIGINT is the only handled signal. Shell-tool children run in their own session (`setsid`), so they leave the process group. HivesOS `proctree` ends the process group on POSIX (a job object on Windows), so on macOS and Linux it does not reach those children. On Linux Codex asks the kernel to signal them when it dies (`prctl`); macOS has no equivalent. This is an open gap for the Codex adapter.
- The page behind `codex-exec-call.json` now hashes `fdeaf2ce3f68`, not the recorded value, so that record is stale.

## One-line skill install (plan item H3, S10)

- Claude Code: `claude plugin install <plugin> --marketplace <owner/repo>` (2.1.292 or later). The repository needs `.claude-plugin/marketplace.json` (`name`, `owner.name`, `plugins`) and `<plugin>/skills/<name>/SKILL.md`. `claude plugin validate <path>` checks it with no model session (exit 0 pass, 1 fail). `CLAUDE_CONFIG_DIR` moves the whole install for a scratch test.
- Codex: two commands, `codex plugin marketplace add <owner/repo>` then `codex plugin add <plugin>@<marketplace>`. Codex also reads the legacy `.claude-plugin/marketplace.json`, so one layout serves both.
- A worker installed a test plugin with both CLIs into scratch config directories and confirmed `list` and `details` show it. Whether the skill fires in a session needs a live run.

## Auth sources the reader does not yet cover (plan item M4)

These were fail-open gaps. The file sources below are covered since 2026-12-04 (`hivesos/auth.py`, plan item M4). Policy delivered through macOS managed preferences, the Windows registry or the Codex cloud bundle is still not read:

- Claude Code managed settings: `/Library/Application Support/ClaudeCode/managed-settings.json` (macOS), `/etc/claude-code/managed-settings.json` (Linux), `C:\Program Files\ClaudeCode\managed-settings.json` (Windows), plus `managed-settings.d/*.json`. Managed settings may set `env` and `apiKeyHelper` and outrank every other file. Not read today.
- The server-managed cache `remote-settings.json` in the config directory. Not read today.
- `ANTHROPIC_CONFIG_DIR` moves the Anthropic profile directory. `auth.py` uses the default path only. `ANTHROPIC_CONFIG_DIR` and `ANTHROPIC_IDENTITY_TOKEN` are not in `hivesos.argv.CLAUDE_BILLING`.
- Codex: since 0.134.0 profiles are separate files `$CODEX_HOME/<name>.config.toml`, selected only by `--profile`. The `profile` and `profiles` keys `auth.py` blocks on are no longer read (fail-closed, harmless but stale). The managed layers `/etc/codex/managed_config.toml`, `/etc/codex/requirements.toml` and the Windows equivalents outrank `-c` and are not read today.

## Records the verifier would not pass

After the conversion to the JSON form, the conversion worker reports that two records would verify `differs` against the live page (not re-checked by the parent): `codex-app-server-model-list` (the page requires `description`, which its parameters do not list) and `claude-code-subagent-frontmatter`. Both need a fresh read and a new record, not an edit of the old one.
