# Phoenix — status report

**As of:** 2026-12-27, open PRs updated 2027-01-01 · **Commit checked:** `1c8f3b2` on `main`
**Read with:** [`SRS.md`](SRS.md) (what the platform must do) ·
[`SRS-2.0.md`](SRS-2.0.md) (Phoenix 2.0, in draft PRs) ·
[`IMPROVEMENTS.md`](IMPROVEMENTS.md) (what to do next)

This report says what is built, what is verified, and how far Phoenix is from its
own definition of "v1 shipped". Every number here was measured on the commit above,
not copied from older documents.

---

## 1. Summary

- **Phoenix works as a single-operator product.** One process runs the governed
  settlement, the real-work loop, the self-improvement cycle, the Software Mechanic,
  and a 20-page web console.
- **All five test suites pass: 596 counted checks, plus the console smoke test.**
- **The constitution has 12 articles.** Each article names the code that enforces it.
- **Phoenix is about 60% of the way to "v1 shipped"** (see §5). The governance core
  is done. The merge gate, a second model on the leaderboard, and a clean week of
  live running are not done.
- **Phoenix is not yet a product that a stranger can use.** It has no user accounts,
  no sign-up, and no billing. One shared token protects the console. This is the
  largest gap between today and a self-serve platform (see
  [`IMPROVEMENTS.md`](IMPROVEMENTS.md) §2).

---

## 2. What is done

### 2.1 Governance core (the constitution, Articles I–XII)

| Article | What it does | Status | Enforcing code |
|---|---|---|---|
| I | One vision, one 0–100% score, one oracle. Only the human adopts a vision. | Done | `gov/vision.py`, `gov/sim_console.py` |
| II | Agents are born by quorum, promoted on merit, and live on (renewed, never retired by the system; only a human retires one). | Done | `gov/economy.py`, `gov/lives.py` |
| III | Limits are read before acting. A blocked action escalates once. | Done | `gov/governor.py`, `sim_console._breaker` |
| IV | Irreversible actions stop at the human gate. The wait is priced and has a timeout ("tacit consent", default 1 hour). | Done | `gov/sim.py` interrupt, `gov/sim_console.py` |
| V | Workers run with no credentials, no network, and cannot edit their tests. | Done (network namespace only where the host allows `unshare`) | `gov/workspace.py` |
| VI | Knowledge has sources, expires, and revives when confirmed again. | Done | `gov/anchor.py` |
| VII | Every decision records why, its inputs, who authorized it, and its outcome. | Done | `gov/anchor.py` |
| VIII | A Board of three seats with separate evidence votes on runaway powers. | Done | `gov/board.py` |
| IX | Inaction is gated: a stall names its binding constraint and escalates. | Done | `gov/sim_console.py` liveness |
| X | The rules have a version and a digest; every decision records the rules and the model that bound it. | Done | `anchor.charter_text`, `anchor.reason_add` |
| XI | The world improves itself (knowledge first, then code). Every improvement stops at the gate. | Done | `gov/improve.py`, `gov/ideas.py`, `gov/research.py` |
| XII | The world designs civic works for its weakest quality (beauty, order, health, knowledge, harmony). | Done | `gov/utopia.py`, `sim.utopia_state` |

### 2.2 Worlds (the places agents work)

| World | What it is | Status |
|---|---|---|
| Settlement | An economy with resources, builds, decay, trade and ages. The cheap oracle. | Live |
| Workspace | A code repository. The test suite is the oracle; failing tests are tasks. | Built. Points at the toy `sandbox/` repo. |
| Phoenix itself | The improvement cycle runs the Mechanic on Phoenix's own code and proposes verified patches as draft PRs. | Built. Off unless `IMPROVE` is set. |

### 2.3 Products inside the repo

| Product | Entry point | Status |
|---|---|---|
| Governor console | `python3 gov/sim_console.py --seed` → port 8788 | Live |
| Software Mechanic (code analysis for other repositories) | `/mechanic`, `mechanic/` | Milestone 1 done (see [`mechanic/README.md`](../mechanic/README.md)) |
| Phoenix Eval and leaderboard | `python3 gov/evalrun.py`, `/leaderboard` | Runner and scorecards built. No race between two models is on record ([`NEXT.md`](../NEXT.md)). |

### 2.4 Console pages (20)

`/` (vision, gate, balance sheet), `/map`, `/map3d`, `/babylon`, `/utopia`, `/agents`,
`/chats`, `/comms`, `/network`, `/skills`, `/leaderboard`, `/work`, `/flow`, `/rules`,
`/logs`, `/models`, `/mechanic`, `/improve`, `/research`, `/admin`.

All pages share one navigation bar and one palette (PR #20). The 3D pages show a
fallback when WebGL is off (PR #24).

### 2.5 Model providers

One seam, `gov/brain.py`, carries every model call and logs tokens, time and errors.

- `BRAIN_API_KEY` → the Ripa gateway (default model `qwen3:30b`).
- `DEEPSEEK_API_KEY` → the runtime backup when the gateway fails (PR #26).
- `/models` has a Test button for each configured model (PR #27).
- With no key, a rule-based brain runs everything.

### 2.6 Operations

| Item | Status |
|---|---|
| Deploy | Docker Compose or Coolify on RupertCloud ([`DEPLOY.md`](../DEPLOY.md)). The live server builds from branch `claude/project-review-1l2hho`, not `main`. |
| Health check | `GET /healthz` returns commit, uptime, data directory, brain and sandbox mode. |
| Durable data | SQLite under `GOV_DATA_DIR` (`/data`). Nightly compressed archives on the same volume. Full JSON export from `/admin`. |
| Access control | `CONSOLE_TOKEN` gates every write. `ADMIN_TOKEN` gates full reset. Reading is open. |
| Tracing | Optional LangSmith traces of every model call. |

---

## 3. What is verified

Measured on 2026-12-27, Python 3.13, on a copy of `main` at `1c8f3b2`:

| Suite | Result |
|---|---|
| `python3 gov/verify.py` | 16 / 16 pass |
| `python3 gov/console_smoke.py` | all pass |
| `python3 gov/verify_work.py` | 26 / 26 pass |
| `python3 mechanic/verify_mechanic.py` | 216 / 216 pass |
| `python3 gov/verify_sim.py` | 338 / 338 pass (about 90 s) |
| **Total** | **596 checks, 0 failures** |

`sandbox/tests` fails on purpose. It is the backlog that worker agents fix.

**Not verified:**

- **CI.** GitHub Actions has not run since 2026-08-03 (runs end in
  `startup_failure` or stay queued). All suites run by hand.
- **The Docker build.** The cloud sandbox cannot reach the Debian mirror.
- **The live server.** This report did not call the live `/healthz`.
- **Real model behaviour.** The suites run with no model key, so they test the
  rule-based fallbacks.

Eleven of the 12 state-machine defects from the 2026-11-15 health check were fixed
in PR #21, with 19 regression checks. The twelfth (L) is cosmetic.

---

## 4. Work in progress (not on `main`)

These are open draft pull requests. They are **not** part of the status above.

| PR | What it does | Opened | Note |
|---|---|---|---|
| #33 | **Phoenix 2.0:** live 3D office and Atrium at `/v2`, content agency world | 2027-01-01 | Still being edited. See [`SRS-2.0.md`](SRS-2.0.md). |
| #32 | **2.0:** agents build their own sandboxed web apps (`/apps`) | 2027-01-01 | See [`SRS-2.0.md`](SRS-2.0.md). |
| #31 | **2.0:** agents' own compact language (`/language`) | 2027-01-01 | See [`SRS-2.0.md`](SRS-2.0.md). |
| #30 | Console journey: one Needs-you panel, action feedback, lighter state poll | 2027-01-01 | Merges cleanly with `main`. |
| #23 | Weekly review fixes for #21 and #25 | 2026-11-19 | Small fixes. Ready to review. |
| #19 | Faster console (gzip, cache); removes Mechanic, code patching and 3D (−44% code) | 2026-10-11 | Conflicts with later work that uses the Mechanic and 3D. Needs a decision. |
| #9 | The Arena: per-role model routing, `/providers`, budget ceilings | 2026-08-06 | Stale. Needed for the eval race. |
| #8 | Logistics harness | 2026-08-06 | Stale. |
| #7 | Security harness and Sentinel | 2026-08-06 | Stale. |
| #6 | Phoenix Lab (research campaigns) | 2026-08-06 | Stale. |
| #5 | The Builder: governed software development, merge gate | 2026-08-06 | Stale. This is most of the "merge gate" roadmap item. |

Closed without merging: #29, self-serve sign-up (2027-01-01).

Phoenix 2.0 (#31, #32, #33) has its own requirements and release plan in
[`SRS-2.0.md`](SRS-2.0.md).

---

## 5. How far: progress toward "v1 shipped"

[`NEXT.md`](../NEXT.md) defines v1 shipped as three conditions:

| Condition | Status | Progress |
|---|---|---|
| The live world is governed for a week without a wedge | Fixes for known wedges are merged (PR #21). No measured clean week is on record. | Partial |
| One real merge-gated code change in `main`, written by an agent | The improvement cycle can open draft PRs. The Builder merge gate (PR #5) is not merged. No agent-written change is on record in `main`. | Not done |
| Two models on the leaderboard | The runner works. No second model is raced. PR #9 (routing) is not merged. | Not done |

An estimate of the whole platform, by area (a judgement, not a measurement):

| Area | Estimate |
|---|---|
| Governance core (Articles I–XII) | 95% |
| Console and observability | 85% |
| Real-work loop and merge gate | 50% |
| Eval and leaderboard | 40% |
| Operations (CI, deploy, backups, monitoring) | 45% |
| Self-serve product (accounts, onboarding, billing) | 5% |

---

## 6. Documents and what they cover

| Document | Covers | Current? |
|---|---|---|
| [`README.md`](../README.md) | Overview, quickstart, console, architecture | Yes (updated with this report) |
| [`CONSTITUTION.md`](../CONSTITUTION.md) | The 12 articles: the normative rules | Yes |
| [`docs/SRS.md`](SRS.md) | Requirements for the platform as built | Yes (new) |
| [`docs/IMPROVEMENTS.md`](IMPROVEMENTS.md) | Ranked gaps and next steps | Yes (new) |
| [`docs/SRS-2.0.md`](SRS-2.0.md) | Phoenix 2.0: requirements, status and release plan | Yes (new) |
| [`NEXT.md`](../NEXT.md) | Roadmap and standing decisions | Partly stale: item 2 names Railway; the host is now RupertCloud |
| [`DEPLOY.md`](../DEPLOY.md) | How to deploy | Yes |
| [`EVAL.md`](../EVAL.md) | Phoenix Eval design | Design |
| [`SRS-Project-Phoenix-v2.md`](../SRS-Project-Phoenix-v2.md) | The v1 → v2 teardown and the first Governor spec | History. Superseded by `docs/SRS.md`. |
| `GOVERNOR.md`, `PROJECT-RECORD.md`, `LINEAGE.md`, `REALWORK.md`, `WORLD-DYNAMICS.md`, `HARNESSES.md` | Design records | History and design |
