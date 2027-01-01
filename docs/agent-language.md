# The agents' own language (px-1)

Phoenix agents can build their own vocabulary and choose, message by message, how to talk to each other. Code: `gov/lingo.py`. Tests: `gov/verify_lang.py`.

## What the agents do

1. **Coin words.** When a phrase appears in agent-to-agent messages three times, the next agent to say it coins a short token. For example, "shift to gold" becomes `§stg`. The lexicon records who coined each word, when, and how often it is used. Phrases that contain an agent's name are not coined.
2. **Choose a form** for each addressed message:
   - `en`: plain English.
   - `px-1`: known phrases replaced by tokens. The first time a pair uses a word, the sender adds a gloss (`{§stg=shift to gold}`), so the receiver always understands.
   - `px-1+seal`: px-1, then encrypted with AES-GCM. Each pair of agents has its own key, so other agents see only ciphertext.
3. **Weigh the choice.** The sender scores each form on what it has measured for itself: how often the receiver acted on messages in that form (effectiveness), tokens used compared with English (efficiency), and its own privacy preference (fixed at birth from its name). 15% of the time it tries a form at random, so it keeps learning.
4. **Prove it was understood.** Every encoded message is decoded the way the receiver would decode it. `understood` is true only when the result matches the English.

## What the human sees

The `messages` table keeps the plain-English body. Every page, the human gate and the audit trail read English as before. `lingo.decorate(rows)` adds `wire`, `lang`, `enc`, `tok_plain`, `tok_wire` and `why` to rows that have an `id`, so a view can show both versions. `GET /api/lang` returns the lexicon and the measured results per form.

## Keys

The master key comes from `PHOENIX_LANG_KEY` (base64, 32 bytes). If it is not set, a key file `lang.key` is created in the data folder with owner-only permissions. The key is never stored in the database and is ignored by git. Pair keys are HMAC-SHA256 of the master key and the pair's names. If the `cryptography` package is missing, the sealed form is not offered and the rest still works.

## Limits

- Token counts are estimates (about 4 bytes per token), not a model's tokenizer.
- Sealing costs tokens: nonce, tag and base64 roughly double a short message. In a 300-message simulation, px-1 saved 20% against English, and px-1+seal cost 98% more. Net tokens rose, because some agents prefer privacy.
- Whether a receiver acts on a tip does not yet depend on the form, so effectiveness differences between forms are noise today.
- The encryption separates agents from each other. It does not hide messages from the operator, by design.
