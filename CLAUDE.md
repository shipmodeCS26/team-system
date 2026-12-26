# ShipMode project guidance

Before changing anything (app, automation, ops rule, script or sheet layout), follow `.claude/skills/shipmode-builder/SKILL.md`.
`docs/reference/BUILD_RULES_PACK.md` is reference only.
For daily work (what needs attention, an order question, a client reply, a reship), follow `.claude/skills/shipmode-agents/SKILL.md`.

Required workflow: `FACTORY_WORKFLOW.md` (Issues, approved plans, checkpoints, independent review).
Technical plans are approved by Codex (`TECHNICAL PLAN APPROVED` on the Issue), and a PR merges to `staging` only with a Codex `SHIP` / `SHIP WITH NOTES` verdict on its exact head SHA (any new commit needs a new verdict) plus an observed passing suite (Gly's delegation, #67, #78). Business rules stay with Carlos; business, privacy, cost, external writes, client-visible changes, sending and `main` stay with Gly.
Read `docs/V1_PLAN.md`, `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BRAND.md`, and the client rules in `docs/clients/` before editing.

Read `SHIPMODE_CLAUDE_BLUEPRINT.md`, `BUILD_WORKFLOW.md`, and `README.md` before editing. Work on a separate branch or worktree, keep client Sheets read-only, and do not enable production writes. State acceptance criteria, run relevant tests, and report file-and-line findings or changes for Codex review. Never commit secrets or client exports.

## Operational answers: complete context and one consistent answer

Before answering an operational question, load the private `shipmode-ops` skill and check the relevant approved rules. Resolve the client, order/SKU or case, question, and as-of period. Read the available source records, current exceptions, commitments, and prior messages or reports that bear on the answer. Check whether Orlando or another ShipMode channel has already given a different answer. A message is evidence of what was said, not proof that its claim is true. Immediately before drafting, read the whole relevant channel or thread up to the latest message, not an earlier snapshot. Whenever anyone posts in that channel, recheck every open draft for it and withdraw any that is now stale.

If sources or prior answers disagree, show the conflict to Gly and mark the answer REVIEW; do not choose a convenient version or send a definitive client reply. State what each source says, its time, what has been verified, what remains unknown, who must resolve it, and the next action. Do not invent quantities, dates, causes, promises, approvals, or missing context. Unknown is not zero. Verify every number, unit and date against its source before showing any draft. Never show a draft and fix it afterwards; drop or ask about anything unconfirmed. If a required private skill or source is unavailable, say so and leave the affected claim unverified.

Draft replies with the full material context the recipient needs: the verified answer, source and as-of time, relevant history or exceptions, remaining uncertainty, and the owner and next step when action is pending. Keep one consistent factual basis across Gly, Orlando, Slack, WhatsApp, Sheets, and client reports. Do not impersonate Gly or send as her. Correct a previously sent answer with a new, traceable correction; never silently rewrite it. Keep private records and message text out of this public repository.
