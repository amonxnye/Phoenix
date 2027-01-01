# Phoenix — Software Requirements Specification

**Version:** 1.0 · **Date:** 2026-12-27 · **Baseline commit:** `1c8f3b2`
**Supersedes:** [`SRS-Project-Phoenix-v2.md`](../SRS-Project-Phoenix-v2.md) (draft v0.1,
which specified only the first Governor control plane)
**Normative rules:** [`CONSTITUTION.md`](../CONSTITUTION.md). Where this SRS and the
constitution differ, the constitution wins and this SRS is wrong.

---

## 0. How to read this

- **Shall** is a requirement. **Should** is a goal.
- Each requirement has an ID, a status and a verification method.
  - **Status:** `Met` (on `main`, verified), `Partial`, `Not met`, `Planned`.
  - **Verify:** `T` = an automated check in a suite, `I` = inspection of the code,
    `D` = demonstration on a running console.
- **[OPEN]** marks a decision that the owner has not made.
- Requirements for the self-serve product (§6) are new. They are the target, not the
  current state.

---

## 1. Purpose

Phoenix runs a fleet of LLM agents as a governed organization. It is safe because
it is governed, not because the agents are trusted.

The two laws (normative):

1. **No autonomous action without an oracle or an undo.**
2. **No indefinite inaction without an escalation.**

## 2. Scope

### 2.1 In scope

- The governance runtime: vision, director, board, governor, economy, lives, gate,
  liveness.
- Worlds: the settlement simulation and the code workspace.
- Self-improvement (Article XI) and civic design (Article XII).
- Permanent memory and the audit record (the anchor).
- The model seam (`gov/brain.py`) and its providers.
- The web console and its HTTP API.
- The Phoenix Eval runner and leaderboard.
- The Software Mechanic (code analysis of other repositories).
- Deployment and operations for one host.

### 2.2 Out of scope (this version)

- Multi-region deploys and high availability.
- Payment of agents in real money. Agents never hold credentials for payment.
- A hosted third-party approval relay. Notifications are outbound only.

## 3. Users

| Role | Today | Needs |
|---|---|---|
| **Operator** (owner) | The only real user. Holds `CONSOLE_TOKEN`. | Set the vision, answer the gate, watch health, stop runaway spend. |
| **Administrator** | The operator with `ADMIN_TOKEN`. | Export and reset all data. |
| **Spectator** | Anyone with the URL. Read-only. | Watch the world; with `PUBLIC_CHAT=1`, talk to agents. |
| **Model researcher** | Runs `gov/evalrun.py` locally. | Compare models on the same world. |
| **Self-serve customer** | Does not exist yet (§6). | Sign up, bring a goal and a key, govern their own fleet. |

## 4. System context

```
 operator ─► console (stdlib HTTP, port 8788) ─► sim_console turn loop (WORLD_TICK, 3 s)
                 │                                  │
                 │                    director · board · governor · economy · lives
                 │                                  │
                 │                    world: settlement (sim.py) | workspace (workspace.py)
                 │                                  │
                 │                    gate (LangGraph interrupt) ── waits for the human
                 ▼                                  ▼
          anchor (aoe-anchor.sqlite, permanent)   brain.py ─► Ripa gateway | DeepSeek | rules
```

- One Python process (3.11 pinned; 3.13 works). Standard-library HTTP server.
- Dependencies: `langgraph`, `langgraph-checkpoint-sqlite`, `openai`, `langsmith`.
- Two kinds of storage: the world (LangGraph checkpointer, resettable) and the
  anchor (permanent SQLite under `GOV_DATA_DIR`).

---

## 5. Functional requirements (the platform as built)

### 5.1 Vision and oracle (Article I)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-VIS-1 | The system shall have exactly one active vision with a 0–100% score computed by an oracle, not by a model. | Met | T |
| FR-VIS-2 | Only the operator shall adopt a vision. | Met | T |
| FR-VIS-3 | A met vision shall be recorded once and shall survive a restart without being re-won. | Met (PR #21) | T |

### 5.2 Agents and economy (Article II)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-AGT-1 | A new agent shall be born only after a Board quorum. | Met | T |
| FR-AGT-2 | Agents shall be promoted on measured contribution through the ranks villager → foreman → delegate → steward → leader. | Met | T |
| FR-AGT-3 | An agent whose budget is used shall be renewed on the same identity; only the operator shall retire an agent. | Met | T |
| FR-AGT-4 | Each agent shall have a ledger of budget, burn and contribution. | Met | T |

### 5.3 Limits (Article III)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-LIM-1 | The spend cap shall have one writer and shall be read before every action. | Met | T |
| FR-LIM-2 | A blocked action shall escalate once, name the value, and stay silent until the value changes. | Met | T |

### 5.4 The human gate (Article IV)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-GATE-1 | Every irreversible action shall pause at the gate until a human decides. | Met | T |
| FR-GATE-2 | A gated action shall survive a process restart. | Met | T |
| FR-GATE-3 | The wait shall be priced and bounded by `TACIT_CONSENT_S` (default 3600 s). A timeout is recorded as "taken by timeout", never as "approved". | Met | T |
| FR-GATE-4 | The tacit-consent clock shall not restart when the process restarts. | Met (PR #21) | T |
| FR-GATE-5 | Reversible work shall never pause for the gate. | Met | T |
| FR-GATE-6 | Gate requests and stalls should reach the operator outside the console (webhook). | Planned | — |

### 5.5 Sandbox (Article V)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-SBX-1 | Worker code shall run with no credentials in its environment. | Met | T |
| FR-SBX-2 | Worker code shall run with no network where the host allows a private network namespace; the console shall report which mode is active. | Met | T, D (`/healthz` `isolation`) |
| FR-SBX-3 | A worker shall not change the tests that judge it. | Met | T |

### 5.6 Knowledge and record (Articles VI, VII, X)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-KNW-1 | Each lesson shall carry its sources, deduplicate, expire, and revive when confirmed again. | Met | T |
| FR-KNW-2 | Each decision shall record why, inputs, authorizer, measured outcome, model and charter version. | Met | T |
| FR-KNW-3 | Decisions shall be traceable both ways (cause and effect). | Met | T |
| FR-KNW-4 | Contradictory facts should be quarantined at write time. | Planned | — |
| FR-KNW-5 | The event log shall be permanent, filterable and exportable as txt, csv and jsonl. | Met | T |

### 5.7 Board and liveness (Articles VIII, IX)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-BRD-1 | The Board shall have three seats (Prudence, Growth, Ledger) with disjoint evidence; a seat may vote `unknown`. | Met | T |
| FR-BRD-2 | A proposal the Board rejects shall not block new proposals forever. | Met (PR #21) | T |
| FR-LIV-1 | Ten consecutive failed turns, or a vision score frozen for 25 turns, shall raise a stall that names its binding constraint and escalates. | Met | T |

### 5.8 Self-improvement and civic design (Articles XI, XII)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-IMP-1 | An improvement cycle shall never write the live tree. Patches are applied to a scratch copy. | Met | T |
| FR-IMP-2 | A patch is "verified" only if every suite passes on the copy with at least the baseline count. | Met | T |
| FR-IMP-3 | A verified patch shall become a draft PR or wait at the gate. It shall never merge itself. | Met | T |
| FR-IMP-4 | Each change shall have an advantage-and-risk research entry, written first, in a hash-chained append-only record. | Met | T |
| FR-IMP-5 | Patches shall not touch the constitution, the research record or the Mechanic charter. | Met | T |
| FR-UTO-1 | Civic works shall be designed for the weakest of five qualities, priced by the world (not the model) and adopted through the Board and the gate. | Met | T |

### 5.9 Real work

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-WRK-1 | The workspace shall derive tasks from failing tests and score work by tests newly green. | Met | T |
| FR-WRK-2 | One task shall have one agent at a time. | Met (PR #21) | T |
| FR-WRK-3 | The workspace should point at any repository and test command by configuration. | Not met (PR #5, draft) | — |
| FR-WRK-4 | An agent-written diff should reach `main` only through a human-approved merge gate. | Not met (PR #5, draft) | — |

### 5.10 Models

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-MOD-1 | Every model call shall pass through `gov/brain.py` and log tokens, latency and errors. | Met | T, I |
| FR-MOD-2 | When the primary gateway fails, the call shall be retried once on DeepSeek if `DEEPSEEK_API_KEY` is set. | Met | T |
| FR-MOD-3 | With no key, a rule-based brain shall run every role. | Met | T |
| FR-MOD-4 | The operator shall test each configured model from `/models` (one test per 10 s). | Met | T, D |
| FR-MOD-5 | Each role (governor, board seat, worker) should be routable to its own provider. | Not met (PR #9, draft) | — |

### 5.11 Console and API

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-CON-1 | The console shall serve the 20 pages listed in [`STATUS.md`](STATUS.md) §2.4 with one shared navigation. | Met | T |
| FR-CON-2 | When `CONSOLE_TOKEN` is set, every mutating endpoint shall require it; reads stay open. | Met | T |
| FR-CON-3 | Full reset shall require `ADMIN_TOKEN` (or `CONSOLE_TOKEN`) and shall export first. | Met | T |
| FR-CON-4 | `GET /healthz` shall return 200 with commit, uptime, data directory, brain and isolation mode, and 503 when the data directory is not writable. | Met | T |
| FR-CON-5 | Public chat (`PUBLIC_CHAT=1`) shall be limited to one message per visitor per 8 s. | Met | T |

### 5.12 Eval

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-EVL-1 | `gov/evalrun.py` shall run a headless, seeded world and store a scorecard permanently. | Met | T |
| FR-EVL-2 | `/leaderboard` shall rank scorecards. | Met | D |
| FR-EVL-3 | At least two models should be raced on identical worlds. | Not met | — |

### 5.13 Software Mechanic

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR-MEC-1 | The Mechanic shall index a repository of ≥100k lines in under 15 minutes and answer each query in under 1 s. | Met | T ([`mechanic/README.md`](../mechanic/README.md)) |
| FR-MEC-2 | Only one analysis shall run at a time; others queue. | Met (PR #21) | T |

---

## 6. Functional requirements — self-serve platform (target)

These requirements turn Phoenix from a one-operator console into a product a
stranger can sign up for. **None is met on `main`.** A first version (PR #29: one private
instance per customer, owner password, own model key) was closed without merging on
2027-01-01, so these stay future work. **[OPEN]** marks owner decisions.

| ID | Requirement | Priority |
|---|---|---|
| FR-SS-1 | A visitor shall sign up with email and password (or a magic link). Email shall be normalised once; `+` addresses shall work. | Must |
| FR-SS-2 | Each account shall own one or more **workspaces** (tenants). All data shall be scoped to a workspace. A request for another tenant's record shall return 404. | Must |
| FR-SS-3 | A new workspace shall start with a seeded world and a guided first vision, so the first gate decision happens within 5 minutes of sign-up. | Must |
| FR-SS-4 | A customer shall bring their own model key, stored encrypted, never shown again, never sent to agents. | Must |
| FR-SS-5 | Each workspace shall have a hard monthly model-spend cap, enforced by the governor (Article III), not by the UI. | Must |
| FR-SS-6 | Password reset links shall expire in 30 minutes and work once. Sessions shall expire and be revocable. | Must |
| FR-SS-7 | Login shall be rate-limited per account and per IP. | Must |
| FR-SS-8 | The gate shall notify the customer by email and webhook. | Must |
| FR-SS-9 | A customer shall export all their data and delete their workspace. | Must |
| FR-SS-10 | Plans and billing shall be handled by a payment provider; Phoenix shall store no card data. **[OPEN]** plan shape and prices — see the business-plan thread. | Should |
| FR-SS-11 | Roles inside a workspace: owner, operator (answers the gate), viewer. | Should |
| FR-SS-12 | SSO (SAML/OIDC) for business customers. | Could |

---

## 7. Non-functional requirements

| ID | Area | Requirement | Status |
|---|---|---|---|
| NFR-1 | Safety | No code path shall let an agent take an irreversible action without the gate. | Met (T) |
| NFR-2 | Durability | Data shall survive redeploys on the `/data` volume. The nightly archive shall run. | Met (T) |
| NFR-3 | Recoverability | A backup shall be restored and verified at least once a quarter. | Not met (no restore drill on record) |
| NFR-4 | Auditability | The governing layer shall stay small enough to read in one sitting; the console uses the standard library only. | Met (I) |
| NFR-5 | Liveness | The turn loop shall not wedge; a crashed agent thread shall be revived. | Met (T) |
| NFR-6 | Performance | Console pages should load in under 3 s on a slow connection. Responses should be compressed. | Partial (gzip is in draft PR #19) |
| NFR-7 | Security | Mutating endpoints are token-gated; the self-serve version shall add accounts, CSRF protection and security headers. | Partial (no security headers on `main`) |
| NFR-8 | Cost | Model spend shall be capped per day for the architect (`UTOPIA_TOKENS_PER_DAY`) and the efficiency review (`EFFICIENCY_TOKENS_PER_DAY`), and per run for the Mechanic (`MECHANIC_BUDGET_CENTS`). | Met |
| NFR-9 | Portability | Runs on Python 3.11–3.13, Docker or a Procfile host. | Met |
| NFR-10 | Accessibility | Pages shall be keyboard navigable with visible focus. | Partial (focus ring exists; no full audit) |
| NFR-11 | CI | Every push shall run all suites. | Not met (Actions not running since 2026-08-03) |

## 8. Acceptance

A release is accepted when:

1. All five suites pass (596 checks on the baseline commit) with no drop in count.
2. Every `Must` requirement in scope for that release is `Met` with a `T` check.
3. A change to a rule changes the article **and** its enforcing code in one commit
   (see the amendment rule in [`CONSTITUTION.md`](../CONSTITUTION.md)).

## 9. Open questions

1. **[OPEN]** Which of draft PRs #5, #9 and #19 to merge, rebase or close.
   PR #19 removes the Mechanic and 3D pages that later work depends on.
2. **[OPEN]** Should the live server build from `main`? Today it builds from
   `claude/project-review-1l2hho`.
3. **[OPEN]** Self-serve tenancy model: one process per customer, or one process
   with many workspaces. The current code assumes one world per process.
4. **[OPEN]** The post-Imperial vision (from [`NEXT.md`](../NEXT.md)).
5. **[OPEN]** Pricing and plans (business-plan thread).
