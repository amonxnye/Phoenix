# Phoenix 2.0 — Software Requirements Specification

**Version:** 2.0 draft · **Date:** 2027-01-01
**Base:** [`SRS.md`](SRS.md) v1.0 (the platform on `main` at `1c8f3b2`). Every v1.0
requirement still holds in 2.0 unless this document says otherwise.
**Normative rules:** [`CONSTITUTION.md`](../CONSTITUTION.md) wins over this document.

> **State of 2.0 on 2027-01-01: built in three draft PRs, none merged, none live.**
> Their suites pass (see §7). The live server still runs 1.x.

---

## 1. What 2.0 is

Phoenix 1.x shows a governed settlement through 20 dense operator pages. Phoenix 2.0
keeps the same governance engine and changes three things:

1. **You can see the organization work.** A live 3D view at `/v2` shows every agent,
   what it is doing and why, who it talks to, what it remembers, and what waits
   for you.
2. **The agents do work a person recognizes.** A content and marketing agency
   replaces food, wood and gold on the 2.0 screens: clients send briefs, agents
   write and review drafts, you approve what goes to the client.
3. **The agents have room of their own.** They may build small web apps when they
   choose, and they may invent a compact language for talking to each other.

The two laws do not change. Each new world has an oracle (a fixed checklist or fixed
checks), and each irreversible step stops at the human gate.

## 2. Where each part is built

| Part | Pull request | Branch | Head | New suite |
|---|---|---|---|---|
| 3D office and Atrium at `/v2`, agency world | [#33](https://github.com/amonxnye/Phoenix/pull/33) | `claude/project-thread-n26g42` | `14b0bcc` | `gov/verify_v2.py` (72) |
| Agents' app studio at `/apps` | [#32](https://github.com/amonxnye/Phoenix/pull/32) | `claude/project-thread-cn00ga` | `41e9337` | `gov/verify_studio.py` (48) |
| Agents' own language at `/language` | [#31](https://github.com/amonxnye/Phoenix/pull/31) | `claude/project-thread-dwv0vt` | `18fe871` | `gov/verify_lang.py` (27) |
| Console journey and Needs-you panel (1.x pages) | [#30](https://github.com/amonxnye/Phoenix/pull/30) | `claude/project-thread-hlbtyo` | `f98a9ff` | — |

Self-serve sign-up (PR #29) was closed without merging on 2027-01-01. It is **not**
part of 2.0. [`SRS.md`](SRS.md) §6 keeps those requirements as future work.

## 3. Users

| Role | Change from 1.x |
|---|---|
| Operator | Gets `/v2` as the main screen. Approves agency drafts and answers the gate from "your desk" or the balcony. |
| Spectator | Can watch `/v2` and open finished agent apps. Cannot act. |
| Agent | New: may build apps, use other agents' apps, coin words, and choose how to send each message. |

## 4. Functional requirements

Status: `Built` = in a draft PR with passing checks. `Open` = not built.
Verify: `T` = automated check, `D` = demonstration in a browser.

### 4.1 The 2.0 views (PR #33)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR2-VIEW-1 | `/v2` shall serve the Atrium by default and the Office at `/v2?view=office`, beside the unchanged 1.x console. | Built | T |
| FR2-VIEW-2 | Every element on screen shall come from records the engine already writes (`GET /api/v2/office`). Nothing is scripted. | Built | T |
| FR2-VIEW-3 | Each agent shall show its rank, progress to the next rank, current task and its stated reason. A click shows the full reason, inputs and authorizer. | Built | T, D |
| FR2-VIEW-4 | Only the stated `why` of a decision shall be shown as "thinking". The view shall not claim hidden model reasoning. | Built | I |
| FR2-VIEW-5 | Messages shall appear as movement between agents; a message that was acted on shall be marked. | Built | D |
| FR2-VIEW-6 | Pending irreversible actions shall appear at the operator's desk with Approve and Reject, which call the existing `POST /api/resume`. | Built | T, D |
| FR2-VIEW-7 | A narrator shall describe each event in one plain sentence; a legend shall explain the view; a recap shall say what moved the goal, what is stuck and what needs the operator. | Built | T |
| FR2-VIEW-8 | The 3D engine (Three.js r188) shall be vendored, with no CDN. WebGPU shall fall back to WebGL 2. | Built | T |
| FR2-VIEW-9 | The view shall work on a phone-sized screen. | Built (emulated Pixel 7 only) | D |
| FR2-VIEW-10 | The view should run on real WebGPU hardware. | Open (no GPU to test) | — |

### 4.2 The agency world (PR #33)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR2-AGY-1 | Invented clients shall send briefs (social post, email, landing page) with topic, audience, required words and length. | Built | T |
| FR2-AGY-2 | The least-loaded agent shall draft; a higher-ranked agent shall review. | Built | T |
| FR2-AGY-3 | A fixed checklist shall be the oracle: length, required words, banned clichés, reading grade 8 or lower, and per-kind rules (email: short subject and one question; landing page: headline and call to action). No model judges a draft. | Built | T |
| FR2-AGY-4 | A failed draft shall go back with reasons, at most 3 revisions. | Built | T |
| FR2-AGY-5 | A passing draft shall wait for the human. Only the human's approval marks it delivered, because delivery to a client cannot be undone. | Built | T |
| FR2-AGY-6 | On delivery, the writer shall earn the brief's value and the reviewer a quarter of it. | Built | T |
| FR2-AGY-7 | No new briefs shall arrive while 4 drafts wait for the human (back-pressure). | Built | T |
| FR2-AGY-8 | Nothing shall be sent outside Phoenix. `AGENCY=0` turns the world off. | Built | T |
| FR2-AGY-9 | The settlement shall keep running underneath; the 2.0 screens shall hide its food, wood and gold activity and say that it is there. | Built | T |
| FR2-AGY-10 | The operator should be able to switch the settlement world off in 2.0. | Open (being added in PR #33; needs Amonte's OK) | — |
| FR2-AGY-11 | Real clients and a real delivery channel (email, social). | Open. Needs a gate design and Amonte's go-ahead. | — |

### 4.3 The app studio (PR #32)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR2-STU-1 | An agent with spare budget (under 60%, not at a gate) shall be offered the studio every `STUDIO_EVERY_TURNS` turns (default 100). It may decline. | Built | T |
| FR2-STU-2 | An app shall be one self-contained HTML page, moving idea → building → testing → done or failed. Only a human may move done → removed. | Built | T |
| FR2-STU-3 | Fixed checks shall be the oracle: at most 150 KB, no network calls, nothing loaded from outside, no frames, and the scripts pass `node --check` in the no-network, no-credentials sandbox. A missing `node` is reported as "skip", never "pass". | Built | T |
| FR2-STU-4 | A done app shall be served at `/apps/<id>/` with a CSP sandbox: opaque origin, `default-src 'none'`, `connect-src 'none'`. | Built | T, D |
| FR2-STU-5 | Limits: 8 builds a day, one offer per agent per 6 h, 40 live apps, one build at a time. `STUDIO=0` turns it off. | Built | T |
| FR2-STU-6 | A restart shall close any half-built app as failed. | Built | T |
| FR2-STU-7 | Each app's value shall be measured: distinct people (once a day) + 3 × agents who chose to use it + 5 × apps built on it. Self-use counts nothing. | Built | T |
| FR2-STU-8 | Publishing an app outside Phoenix. | Open. Needs Amonte's go-ahead. | — |

### 4.4 The agents' language (PR #31)

| ID | Requirement | Status | Verify |
|---|---|---|---|
| FR2-LNG-1 | A phrase used 3 times shall get a short token, credited to the agent who coined it. | Built | T |
| FR2-LNG-2 | For each addressed message the sender shall choose English, compact `px-1`, or `px-1+seal` (AES-CCM, one key per agent pair), weighing its measured acted-on rate, token cost and a fixed privacy trait. | Built | T |
| FR2-LNG-3 | Every encoded message shall be decoded as the receiver would, and the result recorded. | Built | T |
| FR2-LNG-4 | The stored message body shall stay plain English, so the gate and the audit stay readable by a human. | Built | T |
| FR2-LNG-5 | A dictionary and a translator shall be available at `/language` and `/api/lang/*`. | Built | T |
| FR2-LNG-6 | The sealing key shall come from `PHOENIX_LANG_KEY` or `lang.key` on the data volume, never from the repository. | Built | T |

## 5. Non-functional requirements (new or changed in 2.0)

| ID | Requirement | Status |
|---|---|---|
| NFR2-1 | Every 1.x suite shall still pass with the same counts (596). | Met on each PR branch alone |
| NFR2-2 | The 2.0 PRs shall merge together cleanly. | **Not met.** #32 and #33 each conflict with the others in `gov/sim_console.py` (routes and nav). The conflicts are expected to be small. |
| NFR2-3 | JavaScript under `/pages/` shall be served gzipped when the browser accepts it. | Built (#33) |
| NFR2-4 | The `/v2` payload shall stay small enough to poll. | Open: no size budget is set or measured |
| NFR2-5 | `/v2` should be usable by keyboard and screen reader (at least the gate and the recap). | Open: not audited |
| NFR2-6 | Model cost of 2.0 features shall be bounded: the agency falls back to rule-based drafts with `AGENCY_BRAIN=0`; the studio is bounded by its daily limit; the language lowers tokens (px-1 −33% in a 300-message simulation). | Built |

## 6. Release plan for 2.0

| Step | What | Who decides |
|---|---|---|
| 1 | Review and merge #31 (language). It merges cleanly. Set `PHOENIX_LANG_KEY` on the server. | Amonte |
| 2 | Review and merge #32 (studio). Resolve the `sim_console.py` conflict. | Amonte |
| 3 | Finish #33 (the settlement switch), rebase on 1 and 2, review and merge. | Amonte |
| 4 | Merge #30 (console journey). It merges cleanly. | Amonte |
| 5 | Run all eight suites on the merged `main` (596 + 72 + 48 + 27 = 743 checks). | Claude |
| 6 | Update the live branch `claude/project-review-1l2hho` to `main`, then check `/healthz` and `/v2` on the live server. | Amonte's go-ahead, then Claude |

**2.0 is "shipped" when** all four PRs are on `main`, all eight suites pass there,
and `/v2` runs on the live server with the agency delivering at least one approved
brief.

## 7. Verification on 2027-01-01

Each new suite was run on its PR branch head in this thread:

| Suite | Branch head | Result |
|---|---|---|
| `gov/verify_v2.py` | `14b0bcc` | 72 / 72 pass |
| `gov/verify_studio.py` | `41e9337` | 48 / 48 pass |
| `gov/verify_lang.py` | `18fe871` | 27 / 27 pass |

The PRs report the 1.x suites (596 checks) passing on each branch. This thread did
not re-run those on the branches. Not verified: real WebGPU, a live model writing
agency drafts or apps, and anything on the live server.

## 8. Open questions

1. **[OPEN]** Switch the settlement world off in 2.0, or keep it running underneath?
2. **[OPEN]** Make `/v2` the home page, and when to retire 1.x pages.
3. **[OPEN]** Real clients for the agency: where drafts go and how delivery is gated.
4. **[OPEN]** Self-serve after PR #29 was closed: later, or a different approach.
