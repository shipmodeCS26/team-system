---
name: shipmode-builder
description: How to change any part of ShipMode's system - the team-system app, a scheduled task or automation, an ops rule, an ops script, or a client sheet's layout. Use before planning, building, fixing, reviewing or shipping any of them. Not for answering a client or drafting a report (that is the shipmode-ops skill).
---

# ShipMode builder

ShipMode's own way to plan, build, check and ship changes. It adapts the general Build Rules Pack
(`docs/reference/BUILD_RULES_PACK.md`, reference only) to how ShipMode actually runs, and to the
mistakes in Gly's correction log. Where this skill and the pack differ, this skill wins.
Where this skill and Gly's newest message differ, Gly wins, except for "Needs Gly's yes" below.

This repo is public. Never write spreadsheet IDs, Slack channel IDs, keys, passwords, usernames,
customer data or client exports into it, including in this skill, tests, Issues and PRs.

## 1. Start every change the same way

Say in one line: what kind of change it is, its size, and why.

| Kind | Examples | Process |
|---|---|---|
| App | a page, route, calculation or test in `team-system` | `FACTORY_WORKFLOW.md`: Issue, plan, Codex `TECHNICAL PLAN APPROVED`, branch `issue-<n>-<name>`, PR into `staging`, Codex `SHIP` verdict on the exact head SHA + passing suite lets Claude merge to `staging` (Gly, #78); `main` needs observed staging, coverage and rollback |
| Automation | a scheduled task: sheet sync, catch net, EOD drafts, Orlando follow-ups, forecasts | Section 4 below |
| Ops rule | a reply rule, CANNOT-DO item, confidentiality item, report format | Section 3 below: change the one place it lives |
| Ops script | `mur.py`, `murfc.py`, `shipday.py`, `lv.py` | Treat like app code: plan, test against a known day, prove it |
| Sheet layout | a new tab, column or row structure in a client Sheet | Needs Gly's yes (Section 7); client Sheets are read-only to the app |

| Size | ShipMode examples | What is required |
|---|---|---|
| Small | wording on a page, a typo in a report format, a comment | Say the change, make it, prove it (Section 5) |
| Medium | a bug fix, one new figure on an existing page, retiming a task | One message to Gly: goal, files or tasks touched, risks, test, undo. Wait for her yes. App changes: Codex `TECHNICAL PLAN APPROVED` on the Issue stands in for her yes (Gly, #78) |
| Full | a new page or tool, any inventory or forecast calculation, anything a client receives, sign-in, a new automation | Discovery one question at a time (with your recommended answer), then a full plan (pack Section 2 and template B), then Gly's yes. App changes: Codex `TECHNICAL PLAN APPROVED` stands in for her yes, unless the plan holds a business, privacy, cost, external-write, client-visible or sending decision (Gly, #78) |

If unsure, pick the larger size. Anything a client receives, or any number a client sees, is Full.

## 2. Look before you change

Before planning, find everything that reads or writes the same thing. At ShipMode that usually means:
the app, the client Sheet, the scheduled tasks that read that Sheet, the EOD and forecast scripts,
the drafts Gly sends, and Orlando's follow-up list. A change that works alone while a task or report
still uses the old version is half built: list every one of them in the plan and update them together.

## 3. One rule, one place

The daily mess comes mostly from one rule written in several places: a task prompt keeps an old copy
after Gly corrects the rule. Every rule lives in exactly one of these places; everything else points to it.

| Rule | The one place it lives |
|---|---|
| Client inventory and EOD rules (units, bundles, counts) | `client_rules.py`, `muravai_rules.py`, `docs/clients/<client>/RULES.md` |
| Inventory balance and report states | `ledger.py` |
| Brand: logo, colours, fonts | `BRAND.md`, styles in `static/workspace.css` |
| Build process | `FACTORY_WORKFLOW.md` and this skill |
| Reply rules, CANNOT-DO list, confidentiality list, no-assumption gate | the private `shipmode-ops` skill |
| Report layouts (EOD, forecast) | private `EOD_REPORT_FORMAT.md` |
| Promises made to clients | private `COMMITMENTS.md` |
| Business decisions | Carlos's decision sheet and the Dec 16 call transcript |

Rules:
1. Before writing any rule, number or list, search for it in all of the places above and in every task prompt.
2. Found it: point to it. Never retype it into a task prompt, script or page, even "for now".
3. A task prompt says "apply the shipmode-ops rules" and names the format file. It does not copy them.
4. Found two copies that disagree: stop, show Gly both with where they are and what each changes. Do not pick.
5. A rule waiting for Carlos stays unset in code (a TODO and a "not set" state), never a guessed value.

## 4. Changing an automation

Automations fail silently, and a missed run is only noticed when a client asks.

Before you create or change a scheduled task:
1. List the existing tasks and their session. Never create a second task that does the same job.
2. Check the first run time is in the future, in ET, and not on a weekend or holiday unless it should run then.
   (A task created after its slot did not run for weeks.)
3. Write the prompt so it points to rules (Section 3) and only holds what is unique to the task.
4. Say what the task sends or writes. Anything that reaches a client stays a draft for Gly.
5. Keep it efficient: read only records changed since a saved cursor, start with a cheap "anything new?" check
   that stops in one line when nothing changed, and leave math to deterministic code, not the AI.

After the change, prove it (all four, with evidence):
1. The task exists with the right schedule. 2. It is switched on. 3. It has run at its next slot.
4. It left its output: the draft, the Sheet row read back, or the post. Until all four are seen, it is NOT VERIFIED.

Each automation gets a watcher note (Section 9).

## 5. Prove it runs

Never say done, fixed, sent, updated or live without having seen it. Report two lists:
**VERIFIED** (what you ran and what came back) and **NOT VERIFIED** (what is left, and what would check it).

| You changed | Prove it by |
|---|---|
| An app page or route | Opening it on the real address, as an allowed role and a denied role (and signed out), and reading the values on screen |
| A calculation | Comparing with the one official calculation and a known day, for example Muravai's verified Sep 1 EOD |
| A test | Breaking the code on purpose, watching the test fail, then restoring it |
| A Sheet write | Reading the target row (PO name and row) before writing, and reading it back after |
| A scheduled task | The four checks in Section 4 |
| A draft | Opening it in Slack or Gmail and confirming it is the only live draft on that topic |
| The live site | Saying which is true: written, tested, merged to staging, merged to main, live, seen working live. Name the exact commit checked, find the new content in what the site serves, check staging and production separately, and say which Render settings are still missing |

Tests: `python -B -m unittest discover -p 'test_*.py'` from the repo root. Before your change, run them once
and write down what already fails, so you never blame or hide a failure that was there before.

Anything a client will see: before writing code, show Gly the exact recipient-visible example (layout, status
labels, as-of time, what shows when data is missing, who approves, how a correction is sent). Screens also need
their loading, empty, error, review, blocked and saved states, checked on a phone.

## 6. Sent means final (Gly, 2026-12-20)

Anything ShipMode sends (a report, a number, a status, a date, an answer to a client, Orlando or Carlos)
means we are sure of it. So:
- Accuracy comes before speed. Answer when every claim is checked, not as fast as possible.
- Nothing already sent is ever edited, recalculated or replaced in place: past EOD reports, approved counts,
  forecasts, client answers. A late fact goes in the next report or a new message that says what changed.
- Any system that rebuilds a past report must reproduce what was sent, not overwrite it.

## 7. Needs Gly's yes, every time

Ask with the exact action, target and count, and how it would be undone. A yes to something else,
or from an earlier day, does not count. If a safety check blocks you, stop and tell Gly. Never go around it.

- Sending anything to a client, Orlando, Carlos or a Slack channel (prefer a draft Gly sends).
- Writing to a client Sheet, or changing its layout. One standing exception (Gly, 2026-12-20): the ops
  assistant writes Muravai receiving updates directly to the Muravai sheet, always reading the target row
  before writing and reading it back after. Layout changes still need her yes.
- Creating, changing, pausing or deleting a scheduled task.
- Merging to `main`, changing Render settings, or anything that changes the live site. Merging an app PR
  to `staging` is pre-approved only with a Codex `SHIP` / `SHIP WITH NOTES` verdict naming the exact head
  SHA (a new commit needs a new verdict) and an observed passing full suite (Gly, #78). Any other `staging`
  merge still needs her yes.
- Turning on any write flag (`APP_EXTERNAL_WRITES_ENABLED`, live webhooks, inventory writes).
- Deleting or overwriting any file, row, draft or record.
- Anything in ShipSidekick beyond reading (GET only).

When a draft replaces an older one, start the message to Gly with **DELETE: <where> draft about <topic>**,
and create the new draft in the same turn.

## 8. Fixing what broke

1. Say what is wrong, since when, and what changed (a new month, a holiday, an expired key, a task created late, a renamed tab).
2. Reproduce it with the real data. 3. Compare with a case that works. 4. Name the cause with evidence.
5. Make the smallest fix. More than three files is a build: go back to Section 1.
6. Run the same steps and watch the wrong result turn right. Check every other task or page that uses the same data.

Never adjust a number, hide an error or skip a test to make it look fixed. After two failed fixes, stop and tell Gly.

## 9. Memory: learn once

| What | Where |
|---|---|
| Ops mistakes Gly corrected | private `LESSONS.md` (read it in full before ops work) |
| Code and build mistakes | `docs/ERROR_LOG.md` in this repo, template D of the pack |
| One note per automation or tool | private watcher notes: what it does, expected schedule, last success, failure threshold, owner, how it can fail silently, the exact health check, recovery or backfill steps, proof of output |
| Build progress and handoff | `CHECKPOINT` comments on the GitHub Issue (`FACTORY_WORKFLOW.md` section 3) |

A mistake that happens twice becomes an automatic check: a test, a catch-net check or a hook.
Notes go stale: check that a file, task or status is still true before relying on it.

## 10. Review before merge

Codex reviews the diff independently (`FACTORY_WORKFLOW.md` section 6). Also check:
a rule written twice; secrets or client data in code, logs, tests or PR text; sign-in on every route;
errors that turn into zero or an empty list; a job that could run twice or two people at once;
ET dates, month ends and weekends; tests that cannot fail; files changed that were not in the plan.
First line of a review: SHIP, SHIP WITH NOTES, or BLOCKED.

## 11. Talking to Gly

Lead with the result: done, blocked, or needs you. Plain words, short. One question at a time, with your
recommended answer. Never choose for her (days, wording, which PO). Bad news early. End with what is next.
Use the pack's templates (Section 18) for discovery, plans, bug reports, error log entries and done reports.
