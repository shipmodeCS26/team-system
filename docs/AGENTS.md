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

## Settings

| Setting | Meaning |
|---|---|
| `AGENTS_ENABLED=true` | Turns on the My Day page (`/my-day`, sign-in always required). Off by default |
| `AGENTS_RUN_IN_WEB=true` | The website also runs the jobs. Off by default |
| `AGENTS_DB_PATH` | The agents' database file. Default `private/agents.db`, which Git ignores |
| `AGENTS_DEMO=true` | Made-up data, in its own file |

`/api/agents/health` answers only yes or no. Point an outside uptime monitor at it.

**Hosting:** the database is a file, so the site needs a disk that survives a restart. Render's free plan has none
and also sleeps, so the jobs would stop and the history would be lost. Use a paid instance with a persistent disk and
one web instance. The website and the command line share data only when they use the same file.

## Not done yet

- Practised only on made-up messages (`docs/AGENTS_PRACTICE.md`), not on real past cases.
- Clients are kept apart by naming the store in each ShipSidekick request (`X-SSK-Client`). Confirm on a real read that
  an order search for one store never returns another store's order.
- No balance can be VERIFIED until the ShipSidekick comparison at the same cutoff is built, so stock replies are
  always the holding reply.
- Live reads were not tested: the `from`/`to` date filters, the order search and `totalCount` each need one
  authorized read on a real store.
- Calendar days are used for parcel age, as elsewhere in the app; the SOP's business days are still an open decision.
- `INVENTORY_SALES_SOURCE_JSON=ssk` loads in the background, so a one-off command reports it as still loading. Use the
  worker or the website for it.
- Slack and WhatsApp are not read, and My Day always says so. A person or the ops assistant brings the message.
