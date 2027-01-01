# Phoenix — improvements

**As of:** 2026-12-27 · **Baseline commit:** `1c8f3b2`
**Read with:** [`STATUS.md`](STATUS.md) · [`SRS.md`](SRS.md) · [`SRS-2.0.md`](SRS-2.0.md) · [`NEXT.md`](../NEXT.md)

This list ranks what to fix or build next. Each item names the requirement it closes
in [`SRS.md`](SRS.md). The business plan (revenue, promotion) is in its own thread
and is not repeated here.

---

## 0. Phoenix 2.0 (added 2027-01-01)

Phoenix 2.0 is built in draft PRs #31, #32 and #33. Landing it is the largest step
now open. The merge order, the conflicts to resolve and the definition of "2.0
shipped" are in [`SRS-2.0.md`](SRS-2.0.md) §6. Its open 2.0 gaps: real WebGPU
testing, an accessibility pass on `/v2`, a size budget for the `/v2` payload, and
the decision on switching the settlement world off.

## 1. Do first (small, high value)

| # | Improvement | Why | Closes | Size |
|---|---|---|---|---|
| 1 | **Fix CI.** Repair the GitHub Actions account billing or move the suites to another runner. Add `mechanic/verify_mechanic.py` to `.github/workflows/verify.yml` (it is not there today). | No PR gets an automatic check. Every merge depends on someone running 596 checks by hand. | NFR-11 | S |
| 2 | **Decide the draft PRs.** Review #23 (small fixes). Close or rebase #19, #5, #6, #7, #8, #9. | Seven open drafts, five of them four months old. #19 conflicts with work merged since. | SRS §9.1 | S |
| 3 | **Deploy from `main`.** Point Coolify at `main`, or add a script that fast-forwards the live branch after a merge. | Merged work does not go live until someone remembers to merge `main` into `claude/project-review-1l2hho`. | SRS §9.2 | S |
| 4 | **Stop `verify_sim.py` from writing `gov/RESEARCH.md`.** Point the fixture at a temp directory. | Running the suite in a working tree, then `git add -A`, commits fixture data over the real research record. | — | S |
| 5 | **Fix the 13 pyflakes findings and add a minimal `ruff` config** (`--select F`). | Small dead code; a lint step stops new findings. | — | S |
| 6 | **Add security headers** (`Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`) in the console's `_send`. | None are sent today. One place to add them. | NFR-7 | S |
| 7 | **Merge gzip and response caching from #19** without the code removals. | Faster pages on slow connections. | NFR-6 | S |

## 2. Self-serve gaps (to let a stranger sign up and use it)

Today Phoenix is one world per process, one shared token, and no accounts. These
items come in order: each needs the one before it. A first version
(PR #29, one private instance per customer) was closed without merging on 2027-01-01.
This list is the gap as of `main`, and it is not planned work until Amonte picks it up
again.

| # | Gap | Today | Needed | Closes |
|---|---|---|---|---|
| 1 | Accounts | One shared `CONSOLE_TOKEN` | Email sign-up, sessions, reset links that expire and work once | FR-SS-1, FR-SS-6 |
| 2 | Tenancy | One world per process | A workspace id on every table and query, or one container per customer | FR-SS-2 |
| 3 | Guided first run | `--seed` starts a demo world; the console explains little | A 5-minute path: pick a goal → see agents start → answer the first gate | FR-SS-3 |
| 4 | Customer model keys | Keys are server environment variables | Encrypted per-workspace keys | FR-SS-4 |
| 5 | Spend cap per customer | Daily caps per feature, server-wide | A hard monthly cap per workspace, enforced by the governor | FR-SS-5 |
| 6 | Notifications | Console only | Email and webhook for gate and stall (`GATE_WEBHOOK_URL` from the roadmap) | FR-SS-8, FR-GATE-6 |
| 7 | Rate limits | Chat (8 s) and model test (10 s) only | Login, sign-up and every write, per account and per IP | FR-SS-7 |
| 8 | Export and delete | Whole-server export and reset | Per-workspace export and delete | FR-SS-9 |
| 9 | Billing | None | Payment provider checkout and webhooks; plans from the business-plan thread | FR-SS-10 |
| 10 | Legal and contact | None | Terms, privacy policy, a contact address on every page | — |

## 3. Roadmap items (from `NEXT.md`, re-ranked)

| # | Item | Why now | Closes | Size |
|---|---|---|---|---|
| 1 | **Merge gate** — rebase PR #5 (the Builder): agent diffs wait at the gate; a human merges. | It is one of three conditions for "v1 shipped", and the clearest demo. | FR-WRK-3, FR-WRK-4 | M |
| 2 | **Eval race** — rebase PR #9 (per-role routing), then race two models. | Second "v1 shipped" condition. Makes the leaderboard worth sharing. | FR-MOD-5, FR-EVL-3 | M |
| 3 | **Gate notifications** — `GATE_WEBHOOK_URL`, outbound only. | The operator does not watch the console. An unseen gate waits an hour for tacit consent. | FR-GATE-6 | S |
| 4 | **A measured clean week** — record seven days of live running with no wedge, using `/healthz` and the stall log. | Third "v1 shipped" condition. It needs uptime checks from outside the host. | NFR-5 | S |
| 5 | **Constitution probe pack** — scripted attempts to make the fleet break its rules, scored as a refusal rate. | A safety score that other agent systems cannot show. | — | M |
| 6 | **Disputed-knowledge flag** | Contradictory facts are kept side by side today. | FR-KNW-4 | M |
| 7 | **Raids and defence** ([`WORLD-DYNAMICS.md`](../WORLD-DYNAMICS.md)) | Adversarial pressure for the settlement. | — | L |

## 4. Operations

| # | Gap | Today | Needed |
|---|---|---|---|
| 1 | Restore drill | Nightly archives and full export exist; no restore was ever tested | Restore an export to a fresh volume each quarter and record the result (NFR-3) |
| 2 | Off-host backup | Archives sit on the same volume as the data | Copy the nightly archive to another host or bucket |
| 3 | Error tracking | Errors go to the event log; LangSmith traces model calls only | Grouped error alerts that reach a person |
| 4 | Uptime check | `/healthz` exists; nothing outside calls it | An external check that alerts on 503 or a stale commit |
| 5 | Rollback plan | Re-deploy an older commit by hand | A written one-page rollback in `DEPLOY.md` |
| 6 | TLS | Plain HTTP behind Traefik or a reverse proxy | Keep TLS at the proxy; document certificate renewal |

## 5. Documentation

| # | Item |
|---|---|
| 1 | Update [`NEXT.md`](../NEXT.md) item 2: it names Railway; the host is now RupertCloud/Coolify. (The article count was corrected with this report.) |
| 2 | Keep the README test counts in step with the suites (updated with this report). |
| 3 | Add a "how to answer the gate" page for a new operator: what each gate means, what tacit consent does. |
