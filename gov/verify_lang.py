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
    A.msg_send("internal", "ann → bob", f"bob, shift to gold now — turn {i}", to="bob",
               intent="request")
c = A._conn()
lex = dict(c.execute("SELECT phrase, coined_by FROM lang_lexicon").fetchall())
check("a recurring phrase is coined", any("gold" in p for p in lex), str(lex))
check("credited to the agent who said it", set(lex.values()) <= {"ann"}, str(lex))
check("no agent's name is coined into a word", not any("bob" in p for p in lex), str(lex))

print("2. compactness")
body = "bob, shift to gold now — the mill is idle and the advance needs it"
w1, used1 = L.encode(c, "ann", "cat", body)
check("first use carries a gloss", "{" + L.SIGIL in w1, w1)
c.executemany("INSERT OR IGNORE INTO lang_known(pair, token) VALUES(?,?)",
              [(L._pair("ann", "cat"), t) for t in used1])
c.commit()
w2, _ = L.encode(c, "ann", "cat", body)
check("once known, px-1 is shorter than English", L.tokens(w2) < L.tokens(body),
      f"{L.tokens(w2)} vs {L.tokens(body)} tokens: {w2}")

print("3. understanding")
for w in (w1, w2):
    check("decodes to the English", L._norm(L.decode(c, "ann", "cat", w)) == L._norm(body), w)

print("4. sealing")
if L._aesgcm():
    s = L.seal("ann", "cat", w2)
    check("sealed text hides the words", "gold" not in s and s.startswith(L.SEAL_MARK), s)
    check("the pair can read it", L._norm(L.decode(c, "ann", "cat", s)) == L._norm(body))
    try:
        L.unseal("ann", "dan", s)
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
c.close()

n, ok = len(results), sum(results)
print(f"\n{ok}/{n} checks passed")
sys.exit(0 if ok == n else 1)
