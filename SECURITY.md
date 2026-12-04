# Security policy

## Supported versions

HivesOS is pre-release. Only the `main` branch receives fixes.

## Reporting a vulnerability

Use GitHub private vulnerability reporting: open the **Security** tab, then **Report a vulnerability**. Do not open a public issue for a security problem. Redact credentials, tokens and private data from your report.

## What counts

Anything that breaks a guarantee in [docs/security-model.md](docs/security-model.md). Examples:

- a path that launches an agent without a lease, or exceeds the concurrency ceiling
- a way to bypass a billing, sandbox or read-only guard
- secrets reaching logs, prompts or the repository
- stale, tampered or unverified evidence being accepted
- untrusted artifact text changing permissions, rubrics or evals

## What to expect

Best-effort acknowledgement and fix, with no service-level commitment. Reporters are credited unless they ask not to be.
