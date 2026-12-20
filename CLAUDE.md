# ShipMode project guidance

Before changing anything (app, automation, ops rule, script or sheet layout), follow `.claude/skills/shipmode-builder/SKILL.md`.
`docs/reference/BUILD_RULES_PACK.md` is reference only.

Required workflow: `FACTORY_WORKFLOW.md` (Issues, approved plans, checkpoints, independent review).
Technical plans are approved by Codex (`TECHNICAL PLAN APPROVED` on the Issue), and a PR merges to `staging` only with a Codex `SHIP` / `SHIP WITH NOTES` verdict on its exact head SHA (any new commit needs a new verdict) plus an observed passing suite (Gly's delegation, #67, #78). Business rules stay with Carlos; business, privacy, cost, external writes, client-visible changes, sending and `main` stay with Gly.
Read `docs/V1_PLAN.md`, `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BRAND.md`, and the client rules in `docs/clients/` before editing.

Read `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BUILD_WORKFLOW.md`, and `README.md` before editing. Work on a separate branch or worktree, keep client Sheets read-only, and do not enable production writes. State acceptance criteria, run relevant tests, and report file-and-line findings or changes for Codex review. Never commit secrets or client exports.
