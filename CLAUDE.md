# ShipMode project guidance

Before changing anything (app, automation, ops rule, script or sheet layout), follow `.claude/skills/shipmode-builder/SKILL.md`.
`docs/reference/BUILD_RULES_PACK.md` is reference only.

Required workflow: `FACTORY_WORKFLOW.md` (Issues, approved plans, checkpoints, independent review).
Read `docs/V1_PLAN.md`, `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BRAND.md`, and the client rules in `docs/clients/` before editing.

Read `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BUILD_WORKFLOW.md`, and `README.md` before editing. Work on a separate branch or worktree, keep client Sheets read-only, and do not enable production writes. State acceptance criteria, run relevant tests, and report file-and-line findings or changes for Codex review. Never commit secrets or client exports.
