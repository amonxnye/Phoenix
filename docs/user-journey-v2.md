# The operator's journey through Phoenix 2.0

This page maps how a person moves through `/v2` (the Atrium view and the Office view)
and records the journey pass of 2027-01-01.

## Who and what for

The operator watches a content agency of AI agents. The agents write client briefs,
review each other, and pass drafts through a fixed checklist. The operator's main result
is a **decision at the gate**: read a draft, then "Approve and send" or "Ask for another
draft", and see that it took.

```mermaid
flowchart LR
  A[1. Arrive at /v2] --> B[2. Understand the scene]
  B --> C[3. See that a draft waits]
  C --> D[4. Read it and decide]
  D --> E[5. See the result]
  E --> F[6. Watch, replay, recap]
  F --> G[7. Leave; the tab title shows the count]
  G --> C
```

| Step | Before this pass | After this pass |
|---|---|---|
| 2. Understand | The legend opened only if you pressed "What am I looking at?". On a phone that button was cut off by the screen edge. | The legend opens once on the first visit. On a phone the button reads "Help" and fits. The legend ends with "Show the recap", because a phone has no room for the Recap button. |
| 3. See that a draft waits | Only the tab title and the small 3D "Needs you" boards said so. The side panel opens on Talk, and the Decisions tab showed no count. | A "Needs you · N" button in the top bar turns gold while anything waits. The Decisions tab shows the same count. A toast says when a new draft arrives. When nothing waits, the Decisions tab says so and what will appear there. |
| 4. Decide | Reaching a draft took 2 or more presses with no signpost. In the Decisions tab, the draft and its buttons were rebuilt every 2.5 s, so a press could land on a button that had just been replaced. | One press on "Needs you" opens every waiting draft with its text and checklist. The items are kept between polls, so a press is never lost. |
| 5. See the result | The result line was wiped by the next poll within 2.5 s. The "Your decisions" card kept showing a draft you had already decided, with live buttons. | The result stays on the item and also shows as a toast. The view refreshes 0.3 s after the press, and the card drops the decided draft. |

## Measured on a seeded local world

Headless Chromium (SwiftShader), 1366×900 and Pixel 5, rule-based brain.

| Measure | Before | After |
|---|---|---|
| Top bar shows that a decision waits, with one press to open it | no | yes, on desktop and phone |
| Presses from landing to reading a waiting draft | 2 or more, no signpost | 1 |
| Approve result still visible 3 s later | no | yes |
| Decided draft removed from the open card | no | yes, in about 0.3 s |
| Top-bar controls cut off on a phone | 2 ("What am I looking at?", "Office view") | 0 |

## Not changed

No engine, endpoint or 3D scene changed. The button names in the brochure stay on
desktop: "What am I looking at?", "Recap", "Office view", "Replay", "Show reasons".
The "Needs you" place button in the scene nav is unchanged. It still moves the camera.

## Still open

1. Agent ids still read `vil-01`, from the old settlement, inside an agency.
2. Board proposals (development, cap) still link out to the classic console.
3. The phone header truncates the goal name to a few characters.
