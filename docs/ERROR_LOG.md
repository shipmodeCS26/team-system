# Build error log

Code and build mistakes in this repo, one entry per real mistake, added the day it is fixed.
Read the entries that match before similar work. A mistake that repeats becomes an automatic check.
Daily ops mistakes go in the private `LESSONS.md`, never here: this repo is public.

Template:

```
[number]. [short title] ([date])
What happened:
Root cause:
Guard now in place:
Check before:
```

1. Website work reported without saying it was not live (2026-12-16)
What happened: features were merged to staging, but the live Inventory page stayed empty because Render had no Sheets or ShipSidekick settings.
Root cause: "built" and "live" were not told apart, and the live page was not checked.
Guard now in place: `shipmode-builder` skill Section 5 requires naming which stage is true and listing missing Render settings.
Check before: open the live page before saying anything about it.

2. Setup value broke the live sign-in (2026-12-16)
What happened: a pasted password hash with a stray space caused a 500 error after sign-in.
Root cause: setup instructions did not warn about spaces or quotes, and the code did not trim them.
Guard now in place: sign-in accepts a plain password and trims input (PR #61); `/signin-check` reports which part failed.
Check before: when giving a setup value, say "no spaces or quotes before or after".

3. Real credentials nearly committed to the public repo (2026-12-16)
What happened: a real username and password were about to go into a test and a public Issue. A safety check blocked it.
Root cause: test values were copied from the live setup.
Guard now in place: tests and Issues use dummy values only (`shipmode-builder` skill, top of file).
Check before: search the diff for keys, passwords and usernames before every push.

4. Routes and tests uploaded without their page files (2026-10-29, found 2026-12-20)
What happened: a web upload added the `/knowledgebase` routes and tests but not the templates or the sidebar link. Both pages returned a 500 for signed-in users, and 3 tests failed on `main` for weeks.
Root cause: files were added through the GitHub web upload, outside the PR, test and review flow.
Guard now in place: templates added with a "guide not added yet" state (#70). The full suite must pass before any PR (builder skill §5).
Check before: run the full test suite on the branch base and record what already fails.

5. A balance from an approved count ignored missing days (found 2026-12-26)
What happened: with a count of 1,000 and 100 sold on each of 3 days, one missing sales day gave 800 (correct: 700), and no sales data at all gave 1,000. Both could reach VERIFIED. Found on synthetic data; no approval is on file, so no client balance reached VERIFIED.
Root cause: only the estimate path checked that every day was present, and nothing compared the result with ShipSidekick.
Guard now in place: a missing day withholds the number and names the day; every balance stays REVIEW until a same-cutoff ShipSidekick comparison exists (`test_wrong_numbers.py`).
Check before: for any total built from days, pages or rows, test what happens when one of them is missing.
