# ShipMode agents

What they are, how to run them, and how to connect another Claude. Daily use: `.claude/skills/shipmode-agents/SKILL.md`.

## The idea

Plain code collects, compares and lists the work on a schedule. It uses no AI and no Claude plan limit.
Claude does two things: read what someone is asking, and word a reply. A gate checks every reply, and a person
approves every reship and sends every message.

| Job | Runs (Eastern) | Does |
|---|---|---|
| `shipments` | 6:00 AM, 1:00 PM | Finds late parcels and groups them by label day, so a stuck batch is one task |
| `stock_check` | 6:05 AM, 1:05 PM | Compares ShipSidekick stock with each client Sheet |
| `ledger` | 6:10 AM | Runs the stock calculation and stores each balance with its status |
| `receiving` | 6:15 AM, 1:15 PM | Lists missing boxes, unrecorded counts and late arrivals |
| `reships` | hourly, 7:20 AM to 7:20 PM | Follows approved reships and flags a possible duplicate |

| Rule | Where it is enforced |
|---|---|
| A job runs once per slot; a failed or killed run is retried, three attempts at most | `store.py` `claim` |
| A task closes only when a complete read no longer shows it | `store.py` `finish` |
| A stopped worker shows as "did not run", never as all clear | `schedule.py` `health` |
| A typed number, date, promise or status blocks a draft; only VERIFIED, current facts of that client are quoted | `gate.py` |
| One open reship per shipment and item | database index `one_open_case` |
| Approval re-reads everything and needs a signed-in person and a name | `reship.py`, `web.py` |
| Facts and case history can't be edited or deleted | database triggers |
| Only the newest check of an order can be quoted | `store.py` `overtaken` |
| "Create it" shows only after a complete read found no reship; a voided one comes back to a person | `reship.py` `follow` |
| The reason must fit the carrier's record; confirmations last 24 hours | `reship.py` `_evaluate` |
| Clients that were not checked are named on My Day | `my_day.py` |
| The source on/off settings of the website also stop the agents | `sources.py` |
| ShipSidekick data is used only after the store's own orders name that store | `ssk_source.py` `prove_store` |
| Reship decisions are off until ShipMode names who may decide | `web.py` `why_not_decide` |
| Nothing is sent, and nothing is written to ShipSidekick, Shopify or a Sheet | no such code exists here |

The gate is a filter on wording, not a judge of meaning. It can't see whether the thread has a newer message.

## Try it with made-up data (no keys)

    pip install -r requirements.txt
    AGENTS_DEMO=true python -m agents tick
    AGENTS_DEMO=true python -m agents my-day

## Connect another Claude

1. Open this repository, on this branch, in that Claude (Claude Code or Cowork with the folder).
2. It reads `CLAUDE.md`, which points to the `shipmode-agents` skill. Nothing else has to be pasted.
3. First message: "Use the shipmode-agents skill in demo mode and show me My Day."
4. Existing scheduled Claude tasks that read the same Sheets can then become one short task: run
   `python -m agents tick`, then `python -m agents my-day`, and draft only what it lists. Turn off an old task
   only after the new one has been seen working; both are Gly's decision (builder skill, section 7).

For live data the machine needs the same private settings the site uses (`SSK_API_KEY_ALL`, `SSK_API_ENABLED`, the
`INVENTORY_*` settings). Set them privately. Never paste them into a chat, an Issue or this repository.

## Prove the live connections first

    python -m agents live-check

It only reads. For each client it says PASS, FAIL or UNKNOWN: orders from another store never come back, an order
search finds its shipments, the date filter works, stock and Sheets can be read. It prints counts, never an order or a
name. Don't use live answers for a client with a FAIL.

## Midnight stock

A balance is calculated to the end of a day, so it can only be compared with ShipSidekick stock from that same moment.
Between midnight and 1:00 AM Eastern the schedule stores each client's available and committed stock, and the 6:10 AM
calculation puts both numbers next to the balance. `python -m agents compare --client <id>` lists every day. That is
the evidence for the open decision: which ShipSidekick number should match (issues #16 and #34). Until it is decided,
nothing becomes VERIFIED. If the worker is not running at midnight, that day has no comparison and the page says so.

## Backups

Once a day the schedule writes a checked copy to `backups/` next to the database and keeps 14. To restore: stop the
worker, keep the damaged file under another name, copy the newest backup to the `AGENTS_DB_PATH` name, start again.
The copies are on the same disk, so they don't help if the disk is lost: the host's disk snapshots are needed for that.

## Settings

| Setting | Meaning |
|---|---|
| `AGENTS_ENABLED=true` | Turns on the My Day page (`/my-day`, sign-in always required). Off by default |
| `AGENTS_RUN_IN_WEB=true` | The website also runs the jobs. Off by default |
| `AGENTS_DB_PATH` | The agents' database file. Default `private/agents.db`, which Git ignores |
| `RESHIP_APPROVERS` | Sign-in names that may confirm, approve and reject reships, separated by commas. Empty by default: the desk is read-only |
| `AGENTS_DB_IS_PERSISTENT=true` | Someone checked that `AGENTS_DB_PATH` is on storage that survives a restart. Without it the desk stays read-only |
| `AGENTS_DEMO=true` | Made-up data, always in its own `agents-demo.db`, even when `AGENTS_DB_PATH` is set |

`/api/agents/health` answers only yes or no. Point an outside uptime monitor at it.

**Hosting:** the database is a file, so the site needs a disk that survives a restart. Render's free plan has none
and also sleeps, so the jobs would stop and the history would be lost. Use a paid instance with a persistent disk and
one web instance. The website and the command line share data only when they use the same file.

## Not done yet

- The website has one shared sign-in, so the record can show the account but not the person. Separate sign-ins are
  needed before anyone is put in `RESHIP_APPROVERS`.
- Not approved by ShipMode yet: the order of the tasks, 5 or more labels from one day counting as a batch, the
  24-hour confirmations, and the holding reply's wording.
- Practised only on made-up messages (`docs/AGENTS_PRACTICE.md`), not on real past cases.
- Clients are kept apart by naming the store in each ShipSidekick request (`X-SSK-Client`). Confirm on a real read that
  an order search for one store never returns another store's order.
- No balance can be VERIFIED until ShipMode decides which ShipSidekick number must match the midnight comparison, so
  stock replies are always the holding reply.
- Live reads were not tested: the `from`/`to` date filters, the order search and `totalCount` each need one
  authorized read on a real store. `live-check` does this once the key is available.
- Calendar days are used for parcel age, as elsewhere in the app; the SOP's business days are still an open decision.
- Slack and WhatsApp are not read, and My Day always says so. A person or the ops assistant brings the message.
