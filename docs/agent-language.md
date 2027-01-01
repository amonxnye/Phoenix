# The agents' own language (px-1)

Phoenix agents can build their own vocabulary and choose, message by message, how to talk to each other. Code: `gov/lingo.py`. Tests: `gov/verify_lang.py`.

## What the agents do

1. **Coin words.** When a phrase appears in agent-to-agent messages three times, the next agent to say it coins a short token. For example, "send the revised quote" becomes `§strq`. The lexicon records who coined each word, when, and how often it is used. Phrases that contain an agent's name are not coined.
2. **Choose a form** for each addressed message:
   - `en`: plain English.
   - `px-1`: dictionary phrases replaced by tokens. Every agent reads the shared dictionary, so no word is explained inside a message.
   - If no word makes a message shorter, the message goes in English instead (recorded as `en`, or `en+seal` when sealed). No message costs more model tokens than its English.
   - `px-1+seal`: px-1, then encrypted with AES-CCM (8-byte tag). Each pair of agents has its own key, so other agents see only ciphertext. The nonce is derived from the message id and time, so it is not sent. A sealed message costs no extra model tokens: the receiver decrypts in code, and a model only ever reads the px-1 text. The cost is bytes on the channel, reported separately.
3. **Weigh the choice.** The sender scores each form on what it has measured for itself: how often the receiver acted on messages in that form (effectiveness), tokens used compared with English (efficiency), and its own privacy preference (fixed at birth from its name). 15% of the time it tries a form at random, so it keeps learning.
4. **Prove it was understood.** Every encoded message is decoded the way the receiver would decode it. `understood` is true only when the result matches the English.

## What the human sees

The `messages` table keeps the plain-English body. Every page, the human gate and the audit trail read English as before. `lingo.decorate(rows)` adds `wire`, `lang`, `enc`, `tok_plain`, `tok_wire` and `why` to rows that have an `id`, so a view can show both versions. `GET /api/lang` returns the lexicon and the measured results per form.

## Dictionary and translation on demand

- `/language` page: searchable dictionary of every coined word, a box to paste agent text and get English, per-form results, and a Translate button on each recent agent message (sealed ones included).
- `GET /api/lang/dictionary?q=` lists words. `GET /api/lang/translate?id=<message id>` decodes one stored message (decrypted text, each word's meaning, English). `?text=` expands pasted px-1 text; pasted sealed text is refused, because decrypting needs the message.

## Keys

The master key comes from `PHOENIX_LANG_KEY` (base64, 32 bytes). If it is not set, a key file `lang.key` is created in the data folder with owner-only permissions. The key is never stored in the database and is ignored by git. Pair keys are HMAC-SHA256 of the master key and the pair's names. If the `cryptography` package is missing, the sealed form is not offered and the rest still works.

## The token leak fixed on 2027-01-01

The first version added a gloss the first time each pair of agents used a word. The live fleet has 12 agents, which is 66 pairs, so most messages paid to explain a word the fleet already knew. The live panel showed -30 tokens saved. In a 300-message replay of agency messages, glosses cost 459 tokens and 180 messages were longer than English. After the fix, no message is longer than English and the same replay saves 1,045 tokens (about 21%).

## Limits

- Token counts are estimates (about 4 bytes per token), not a model's tokenizer.
- Sealing costs bytes, not model tokens: 8 bytes of tag plus base85 (25%). No model in Phoenix reads agent messages today; if one ever does, it must read the decrypted text.
- Whether a receiver acts on a tip does not yet depend on the form, so effectiveness differences between forms are noise today.
- The encryption separates agents from each other. It does not hide messages from the operator, by design.
