# Governance

HivesOS has a benevolent dictator. The project lead, Sabir Semerkant, makes every decision about what merges, what ships and what the specification says. Everyone else proposes.

## Who decides

- **Only the project lead merges.** No other person and no agent merges, tags a release or pushes to `main`.
- **Everything else is a proposal.** Pull requests, issues, audit findings, judge verdicts and recommendations from HivesOS agents are inputs to the lead's decision, not decisions. An approved finding inside a HivesOS run means approved to implement on a branch. It never means approved to merge.
- **The lead's decision is final.** Reasons are given when practical. Disagreement is welcome in issues. Anyone may fork under the terms of the license.

## Specification changes

`HIVESOS.md` changes only on the lead's explicit approval. Each change is recorded in Appendix B of the specification and in [CHANGELOG.md](CHANGELOG.md), with the hash of the text before and after. A change has no audit standing until it has passed the [audit protocol](docs/audit-protocol.md).

## Releases

The lead authorizes every tag and release. A HivesOS release receipt is evidence for the lead's decision, not the authorization itself. This matches the specification: the user remains the release authority for external side effects.

## Maintainers

There are none besides the lead. The lead may grant triage access to help with issues. Merge rights stay with the lead.

## How to propose a change

Read [CONTRIBUTING.md](CONTRIBUTING.md), open an issue or a pull request, and include evidence. The lead merges, requests changes or closes.
