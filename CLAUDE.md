# CLAUDE.md

@AGENTS.md

## Claude Code specifics

- `main-orchestrator` is Claude Code on the latest qualified Sonnet at XHIGH effort. If that is unavailable, report a blocker. Do not substitute Opus or Astra. (HIVESOS.md section 1)
- Once the broker exists, launch every agent through it. Never bypass leases or the concurrency ceiling of 12 live subagents per root task.
- Do not install generated agent definitions into `~/.claude/agents` or change global configuration from this repository. Cutover from the existing workflow is a separate step that needs the owner's authorization. (HIVESOS.md section 11)
- Read `HIVESOS.md` before changing design, and keep `docs/` consistent with it.
