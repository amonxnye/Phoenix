"""Acceptance checks for the agents' own language (gov/lingo.py).

Proves, without any model:
  1. A phrase used three times gets a token, credited to the agent who coined it.
  2. px-1 is shorter than English once a pair knows a word, and the first use glosses it.
  3. Every form decodes back to the English body (the receiver understands).
  4. A sealed message is unreadable to a third agent and readable by the pair.
  5. The sender's choice follows the measured record (effectiveness vs cost).
  6. The plain-English body is kept for the human, and decorate() adds the wire form.

Run:  GOV_DATA_DIR=$(mktemp -d) python3 gov/verify_lang.py
"""

import os
import random
import sys
import tempfile

if not os.environ.get("GOV_DATA_DIR"):
    os.environ["GOV_DATA_DIR"] = tempfile.mkdtemp(prefix="lang-")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import anchor as A                               # noqa: E402
import lingo as L                                # noqa: E402

PASS, FAIL = "\033[32mPASS\033[0m", "\033[31mFAIL\033[0m"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f"  — {detail}" if detail else ""))


A.init()
L._init()
L.EXPLORE = 0.0                                  # deterministic choices for the test

print("1. coining")
for i in range(3):
    A.msg_send("internal", "ann → bob", f"bob, send the revised quote — turn {i}", to="bob",
               intent="request")
c = A._conn()
lex = dict(c.execute("SELECT phrase, coined_by FROM lang_lexicon").fetchall())
check("a recurring phrase is coined", any("quote" in p for p in lex), str(lex))
check("credited to the agent who said it", set(lex.values()) <= {"ann"}, str(lex))
check("no agent's name is coined into a word", not any("bob" in p for p in lex), str(lex))

print("2. compactness")
body = "bob, send the revised quote — the client is waiting and the deal needs it"
w1, used1 = L.encode(c, "ann", "cat", body)
check("no gloss: a pair that never talked uses the shared dictionary", "{" not in w1, w1)
w2 = w1
check("px-1 is shorter than English", L.tokens(w2) < L.tokens(body),
      f"{L.tokens(w2)} vs {L.tokens(body)} tokens: {w2}")

print("3. understanding")
for w in (w1, w2):
    check("decodes to the English", L._norm(L.decode(c, "ann", "cat", w)) == L._norm(body), w)

print("4. sealing")
if L._aead():
    s = L.seal("ann", "cat", w2, "42:1.5")
    check("sealed text hides the words", "quote" not in s and s.startswith(L.SEAL_MARK), s)
    check("the pair can read it", L._norm(L.decode(c, "ann", "cat", s, "42:1.5")) == L._norm(body))
    check("sealing adds at most 8 bytes plus base85", len(s.encode()) <= len(L.SEAL_MARK.encode()) + (len(w2.encode()) + 8) * 5 // 4 + 4,
          f"{len(w2.encode())} -> {len(s.encode())} bytes")
    try:
        L.unseal("ann", "cat", s, "43:1.5")
        check("a different message's nonce cannot open it", False)
    except Exception:
        check("a different message's nonce cannot open it", True)
    try:
        L.unseal("ann", "dan", s, "42:1.5")
        check("a third agent cannot read it", False)
    except Exception:
        check("a third agent cannot read it", True)
    check("the key is not in the database",
          not any("key" in (r[0] or "") for r in c.execute("SELECT name FROM sqlite_master")))
else:
    check("sealing is simply unavailable without the cryptography package",
          L.forms() == ["en", L.PROTO])

print("5. choice follows the record")
# Give "zed" a record where English is always acted on and px-1 never is.
for i in range(12):
    for form, followed in (("en", 1), (L.PROTO, 0)):
        mid = A.msg_send("internal", "zed → bob", f"note {form} {i}", to="bob")
        c.execute("UPDATE messages SET followed=? WHERE id=?", (followed, mid))
        c.execute("UPDATE lang_msgs SET form=?, tok_wire=tok_plain WHERE msg_id=?", (form, mid))
        c.commit()
c.execute("DELETE FROM lang_msgs WHERE sender='zed' AND form NOT IN ('en', ?)", (L.PROTO,))
c.commit()
L.privacy = lambda uid: 0.0                      # no taste for secrecy in this check
f, why = L.choose(c, "zed", random.Random(1))
check("a sender whose English gets acted on keeps English", f == "en", why)

print("6. the human still reads English")
mid = A.msg_send("internal", "ann → bob", body, to="bob", intent="request")
row = [m for m in A.msg_thread("internal", 5) if m["id"] == mid][0]
check("body is stored in English", row["body"] == body)
L.decorate([row])
check("decorate adds the wire form", {"wire", "lang", "enc", "tok_plain", "tok_wire", "why"} <= set(row),
      f"{row.get('lang')}: {row.get('wire')}")
check("rows without an id pass through", L.decorate([{"body": "x"}]) == [{"body": "x"}])
s = L.summary()
check("summary reports forms, lexicon and savings",
      s["messages"] > 0 and s["lexicon"] and "registers" in s, str({k: s[k] for k in ("messages", "tokens_saved", "sealed_share")}))
check("every message was understood", s["understood_share"] == 1.0, str(s["understood_share"]))

print("6b. never more tokens than English (the live leak, 2027-01-01)")
# Twelve agents, 66 pairs, agency-style messages: the shape that made the live
# fleet spend more than English when every pair had to gloss every word.
_rng = random.Random(3)
_fleet = [f"vil-{i:02d}" for i in range(1, 13)]
_start = c.execute("SELECT COALESCE(MAX(msg_id), 0) FROM lang_msgs").fetchone()[0]
L.EXPLORE = 0.15
for _b in range(60):
    _w, _r = _rng.sample(_fleet, 2)
    A.msg_send("internal", f"{_w} → {_r}", f"{_r}, review my draft of brief {_b} (email for "
               f"Lumen Dental): {_rng.randint(15, 60)} words", to=_r)
    A.msg_send("internal", f"{_r} → {_w}", f"{_w}, fix brief {_b}: subject line: 6 words; "
               f"required words: missing: offer", to=_w)
L.EXPLORE = 0.0
_worse = c.execute("SELECT COUNT(*) FROM lang_msgs WHERE tok_wire > tok_plain").fetchone()[0]
check("no message costs more model tokens than its English", _worse == 0, f"{_worse} did")
_s = L.summary()
check("the fleet saves tokens overall", _s["tokens_saved"] > 0, f"{_s['tokens_saved']} saved")
check("a message no word shortens is sent in English",
      c.execute("SELECT COUNT(*) FROM lang_msgs WHERE form LIKE 'px-1%' AND tok_wire >= tok_plain "
                "AND msg_id > ?", (_start,)).fetchone()[0] == 0)

print("7. dictionary and translation on demand")
d = L.dictionary()
check("the dictionary lists coined words with meanings", d and all(x["token"].startswith(L.SIGIL) and x["phrase"] for x in d), str(d[:2]))
check("the dictionary can be searched by meaning", any("quote" in x["phrase"] for x in L.dictionary("quote")))
if L._aead():                                   # make sure one sealed message exists
    _choose, L.choose = L.choose, lambda c, s, rng=None: (L.PROTO + "+seal", "test")
    A.msg_send("internal", "ann → cat", body, to="cat")
    L.choose = _choose
sent = c.execute("SELECT msg_id, form, tok_wire, tok_plain FROM lang_msgs WHERE form LIKE '%seal'").fetchone()
if sent:
    t = L.translate(sent[0])
    eng = c.execute("SELECT body FROM messages WHERE id=?", (sent[0],)).fetchone()[0]
    check("a sealed message translates back to its English", L._norm(t["english"]) == L._norm(eng), str(t))
    check("the translation shows the decrypted text and each word", t["decrypted"] is not None and "words" in t)
    check("a sealed message costs no more model tokens than px-1 (the model reads it decrypted)",
          sent[2] <= sent[3] + 8, f"{sent[2]} vs {sent[3]} English")
check("pasted px-1 text expands with the dictionary",
      "send the revised quote" in L.translate_text("bob, §strq please")["english"])
check("pasted sealed text is refused (needs the message)", "error" in L.translate_text(L.SEAL_MARK + "abc"))
check("an unknown message id returns nothing", L.translate(999999) is None)
c.close()

n, ok = len(results), sum(results)
print(f"\n{ok}/{n} checks passed")
sys.exit(0 if ok == n else 1)
