# The operator's journey through the Phoenix console

This page maps how a person moves through the console, from the first visit to the
main result, and records the polish pass of 2026-12-27 against that path.

## Who and what for

The user is the **operator**: the one human gate of the fleet. The fleet works on its own.
The operator's main result is a **decision**: approve or reject what the fleet cannot do
alone (the irreversible age-up, a new development, a new vision, a spend cap, a code
improvement to Phoenix itself), and then see what the decision did.

## The journey

```mermaid
flowchart LR
  A[1. Arrive at /] --> B[2. Understand what this is]
  B --> C[3. See what needs me]
  C --> D[4. Decide]
  D --> E[5. See the result]
  E --> F[6. Ask why: /flow, /logs, /rules]
  E --> G[7. Leave; come back when the tab title shows a count]
  G --> C
```

| Step | Before this pass | After this pass |
|---|---|---|
| 1. Arrive | Tab title "The Governor — Age of Empires". 20 page titles named 6 different ways. | Every page is "Page — Phoenix". The home tab shows the count of open decisions, for example "(2) The Governor — Phoenix". |
| 2. Understand | Nothing said what Phoenix is or what the operator does. | A first-visit note says it in three sentences and links to the rules and the decision flow. "Got it" hides it for good (kept in the browser). |
| 3. See what needs me | Decisions were in 4 places on the home page (header, command queue, development card, strategy card) plus the Self-improvement page. Idle villagers showed "awaiting approval", the same words as the real gate. | One **Needs you** panel at the top of the page lists every open decision, the most binding first, each with its buttons and what silence does (tacit consent, Article IV.7). Code improvements waiting at /improve appear there with a link. Idle villagers now read "awaiting orders". |
| 4. Decide | A click gave no sign. A double click sent the request twice. | The button is disabled while its request runs. |
| 5. See the result | Nothing confirmed or reported failure. An approval the treasury could not pay looked like a success. | A short status line says what happened, or why it did not ("Approval received, but the treasury cannot pay yet"). Errors from the server are shown in words. |
| Phone | The operator controls filled the first screen; the gate was on the second screen. /models was wider than the screen. | Operator controls fold into one line on a phone. The gate is on the first screen. /models fits. |

## How "20% better" was measured

The ask was "polish by 20%". I measured the steps of the journey above on a seeded local
world (rule-based brain, `IMPROVE=0`), with headless Chromium at 1366×900 and as a Pixel 5.
The target was at least 20% better on every measure.

| Measure | Before | After | Change |
|---|---|---|---|
| Places to look for open decisions | 5 | 1 | −80% |
| Scroll to the irreversible "Approve", desktop | 550 px | 277 px | −50% |
| Scroll to the irreversible "Approve", phone (screen is 727 px) | 959 px, second screen | 468 px, first screen | −51% |
| Home-page actions that report their result | 0 of 11 | 11 of 11 | +11 |
| `/api/state` size, fetched every second by each open home page | 84,639 bytes, growing each turn | about 31,600 bytes, bounded | −63% |
| Page titles that follow one pattern | 13 of 20 ("Page — The Governor"); 7 others in 5 more styles | 20 of 20 | +7 |
| Pages wider than a phone screen | 1 (/models) | 0 | −100% |

The `/api/state` saving comes from sending only the last 20 lines of each unit's own log.
No page reads more than that; the full log stays in the checkpointer.

## What did not change

The data, the endpoints, the rules and every existing section of the home page stay. The
Needs-you panel repeats the gate buttons that the command queue and the development card
already have; it does not replace them.

## Friction still open (for a later pass)

1. The top nav has 19 links in one row. On a phone it scrolls sideways with no hint.
2. The command queue mixes the one irreversible gate with routine "villager idle" rows.
3. `/map3d` took about 16 s to settle in headless Chromium; `/babylon` about 6 s.
4. The console has no login. The self-serve work covers accounts and sign-in.
