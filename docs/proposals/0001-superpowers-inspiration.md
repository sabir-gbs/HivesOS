# Proposal 0001: ideas from obra/superpowers

Status: proposed. Nothing here is applied. The project lead decides what merges ([GOVERNANCE.md](../../GOVERNANCE.md)).

Source: [obra/superpowers](https://github.com/obra/superpowers), MIT licensed. Read on 2026-12-02 from `main` at commit `22f0b463e7a5`. The latest release is v7.0.2 (2026-11-03), and `main` is newer. These are ideas, not copied text.

What was read in full or in part: `README.md`, `AGENTS.md`, `.github/PULL_REQUEST_TEMPLATE.md`, `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `hooks/hooks.json`, `hooks/session-start`, `.version-bump.json`, and the first lines of the skills `subagent-driven-development`, `verification-before-completion`, `finishing-a-development-branch` and `diagnosing-superpowers`. Not read: the bodies of `brainstorming`, `writing-plans`, `executing-plans`, `writing-skills`, the porting guide, and the test directories. Claims about those are unknown.

## Proposals, in suggested order

| # | Idea | Source | HivesOS change | Effort |
|---|---|---|---|---|
| 1 | Agent contributor gate. A pull request must disclose the model, harness version and installed plugins, carry a short human-written summary, name the real problem hit, and show a search for existing pull requests. No bulk or speculative pull requests. | `AGENTS.md`, `.github/PULL_REQUEST_TEMPLATE.md` | Extend our PR template and `AGENTS.md`. Fits the lead-merges model and the spec's provenance records (actual model and effort). | Low |
| 2 | One repository, one manifest per harness, and an install acceptance test: open a clean session, send one fixed message, and the bootstrap must visibly load. | `README.md`, `.claude-plugin/plugin.json`, `AGENTS.md` | Stage S10. Add `.claude-plugin/plugin.json` and `marketplace.json`. The acceptance test is a fresh session that prints the HivesOS preflight report (spec section 3, step 7). Their Claude Code install is two slash commands, so a true one-liner must be checked against the live official Claude Code documentation first (spec section 7.4). | Medium |
| 3 | One version source, with a script that updates every manifest and an audit that finds disagreements. | `.version-bump.json` lists 12 files and fields | One version file plus a test that `plugin.json`, `marketplace.json`, `CITATION.cff` and the `CHANGELOG.md` heading agree. Needed before 1.0.0. | Low |
| 4 | A SessionStart hook that re-injects the bootstrap on `startup`, `clear` and `compact`, written to work with a broken PATH. | `hooks/hooks.json`, `hooks/session-start` | The mechanism for the spec's in-session identity check and orchestrator policy. Hook inputs must be verified in the live official docs before use. | Medium |
| 5 | Evidence before claims: identify the proving command, run it fresh, read the full output, then claim. A table of claim, what it requires, and what is not enough. | `skills/verification-before-completion/SKILL.md` | Already stricter in spec sections 7.2 to 7.4. Adopt the gate wording in work-package briefs. | Low |
| 6 | A ledger of rulings: `Ruling: what, why, cost if wrong`, and stop only for four named conditions (irreversible action, security-sensitive action, side effect outside the worktree, a plan too broken to follow). | `skills/subagent-driven-development/SKILL.md` | A `ruling` event in the log. Tension with no-guessing: a ruling must cite its basis in the spec, and an unanswerable gap stays `unknown` or `blocked`. Spec amendment candidate. | Medium |
| 7 | Per-task review in two passes (spec compliance, then quality), then a broad final review. | `skills/subagent-driven-development/SKILL.md` | A cheap per-work-package review before integration, ahead of the three audit rounds. Candidate for S6. | Medium |
| 8 | A diagnose skill: every finding cites `path:line`, every number comes from a command, and a scrubbed bundle can be exported for a bug report. | `skills/diagnosing-superpowers/SKILL.md` | `hivesos diagnose` over the event log, redacting secrets, so public bug reports are safe. Post 1.0.0. | Medium |
| 9 | A finishing menu: run the full tests first, detect worktree state, then present structured options (merge, pull request, keep, discard) and clean up. | `skills/finishing-a-development-branch/SKILL.md` | The end-of-task handoff to the lead. The system presents options and the lead decides. | Low |
| 10 | Zero dependencies by design, and skill behavior tested with evals. | `README.md` (philosophy), `AGENTS.md` | Already true for HivesOS. Add behavior evals for role instructions, which closes plan finding F-03. | Medium |

## Risks and non-goals

- **Coexistence.** Superpowers is installed on many Claude Code setups, and both it and HivesOS use SessionStart hooks. HivesOS needs an acceptance test with both installed. Their interaction is unknown until tested.
- **Not adopted:** their policy of rarely accepting new skills, and any Node-based tooling. HivesOS version 1 stays Python with the standard library only.
- **Reach beyond Claude Code.** Their README lists 16 harnesses, each with a manifest. HivesOS is Claude Code first with Codex as a delegated environment, so a Codex manifest is a later option and not a goal for 1.0.0.
