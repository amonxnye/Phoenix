"""Lingo — the agents' own language, and their choice of how to use it.

Agents talk to each other in English by default (anchor.msg_send). This module lets
them do three more things, all measured and all on the record:

1. COIN WORDS. When a phrase keeps recurring in agent-to-agent messages (three uses or
   more), the agent who says it next coins a short token for it: "send the revised
   quote" becomes "§strq". Tokens live in a shared lexicon, with who coined them and when.

2. CHOOSE A FORM for each addressed message:
     en          plain English, as before
     px-1        the compact protocol: dictionary phrases replaced by tokens. Every
                 agent reads the shared dictionary, so no word is explained inline.
                 If no word makes a message shorter, it goes in English instead.
     px-1+seal   px-1, then encrypted (AES-CCM, 8-byte tag) under a key only that
                 pair shares. Other agents on the channel see ciphertext. It costs
                 no extra model tokens: the receiver decrypts in code before any model
                 could read it, so a model only ever reads the px-1 text. The cost is
                 bytes on the channel, recorded separately as `bytes_wire`.
   The choice is the sender's own. It weighs three measured things: how often the
   receiver acted on messages in that form (effectiveness), how many tokens the form
   cost against plain English (efficiency), and its own privacy temperament (fixed at
   birth from its name, as lives.temperament is). It sometimes explores at random.

3. PROVE THE CHANNEL. Every encoded message is decoded again as the receiver would
   decode it. `understood` is True only when the decoded text matches the English.

What this module does NOT do: hide anything from the human. The messages table keeps
the plain-English body, so the human gate, the audit trail and every page stay
readable. The encryption is between agents. See docs/agent-language.md.
"""

import base64
import hashlib
import hmac
import json
import math
import os
import random
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import anchor                                    # noqa: E402

PROTO = "px-1"
SIGIL = "§"
SEAL_MARK = "⟐"
COIN_AFTER = 3            # a phrase seen this many times earns a token
LEXICON_MAX = 200
EXPLORE = 0.15            # how often a sender tries a form at random
COST_WEIGHT = 0.5         # how much a token costs against being acted on
PRIOR_RATIO = {"en": 1.0, PROTO: 0.8, PROTO + "+seal": 0.8}   # before any data
# A chosen px-1 form falls back to English (recorded as "en" / "en+seal") when no
# dictionary word makes the message shorter: no message ever costs more than English.
TAG = 8                   # AES-CCM tag bytes: 64-bit authentication, half of GCM's overhead

_STOP = {"the", "a", "an", "to", "of", "and", "or", "is", "it", "in", "on", "for",
         "we", "you", "i", "be", "at", "by", "your", "our", "my", "this", "that"}
_ready = False


# ── storage ───────────────────────────────────────────────────────────────────

def _init() -> bool:
    global _ready
    if _ready:
        return True
    try:
        c = anchor._conn()
        try:
            c.execute("CREATE TABLE IF NOT EXISTS lang_lexicon(token TEXT PRIMARY KEY, "
                      "phrase TEXT UNIQUE, coined_by TEXT, ts REAL, uses INT DEFAULT 0)")
            c.execute("CREATE TABLE IF NOT EXISTS lang_ngrams(phrase TEXT PRIMARY KEY, "
                      "n INT DEFAULT 0)")
            c.execute("CREATE TABLE IF NOT EXISTS lang_msgs(msg_id INTEGER PRIMARY KEY, "
                      "sender TEXT, receiver TEXT, form TEXT, wire TEXT, enc INT, "
                      "tok_plain INT, tok_wire INT, understood INT, why TEXT, ts REAL, "
                      "bytes_plain INT, bytes_wire INT)")
            c.commit()
        finally:
            c.close()
        _ready = True
    except sqlite3.Error:
        _ready = False
    return _ready


def tokens(text: str) -> int:
    """Estimated model tokens: about four characters each (UTF-8 bytes, so the
    sigil and the seal mark are not free). An estimate, labelled as one."""
    return max(1, math.ceil(len(text.encode("utf-8")) / 4))


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _pair(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


# ── encryption (AES-CCM, one key per pair) ────────────────────────────────────

def _aead():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESCCM
        return AESCCM
    except Exception:
        return None


def _master_key() -> bytes:
    """PHOENIX_LANG_KEY (base64, 32 bytes) if set; otherwise a key file created once
    in the data folder with owner-only permissions. Never stored in the database."""
    env = os.environ.get("PHOENIX_LANG_KEY", "").strip()
    if env:
        try:
            k = base64.b64decode(env)
            if len(k) == 32:
                return k
        except Exception:
            pass
    path = os.path.join(anchor._DATA_DIR, "lang.key")
    try:
        with open(path, "rb") as f:
            k = f.read()
        if len(k) == 32:
            return k
    except OSError:
        pass
    k = os.urandom(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(k)
    return k


def _pair_key(a: str, b: str) -> bytes:
    return hmac.new(_master_key(), b"pair:" + _pair(a, b).encode(), hashlib.sha256).digest()


def _nonce(a: str, b: str, nonce_seed: str) -> bytes:
    """Not sent on the wire: both ends derive it from the message's own id and
    timestamp, which are unique even across database resets under one key."""
    return hmac.new(_pair_key(a, b), b"nonce:" + nonce_seed.encode(), hashlib.sha256).digest()[:12]


def seal(a: str, b: str, text: str, nonce_seed: str) -> str:
    ct = _aead()(_pair_key(a, b), tag_length=TAG).encrypt(
        _nonce(a, b, nonce_seed), text.encode(), _pair(a, b).encode())
    return SEAL_MARK + base64.b85encode(ct).decode()


def unseal(a: str, b: str, wire: str, nonce_seed: str) -> str:
    ct = base64.b85decode(wire[len(SEAL_MARK):])
    return _aead()(_pair_key(a, b), tag_length=TAG).decrypt(
        _nonce(a, b, nonce_seed), ct, _pair(a, b).encode()).decode()


def _seed(c, msg_id: int) -> str:
    row = c.execute("SELECT ts FROM messages WHERE id=?", (msg_id,)).fetchone()
    return f"{msg_id}:{row[0]!r}" if row else str(msg_id)


def forms() -> list[str]:
    return ["en", PROTO] + ([PROTO + "+seal"] if _aead() else [])


# ── the lexicon: coining and using words ──────────────────────────────────────

def _words(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower())


def _ngrams(text: str) -> set[str]:
    w = _words(text)
    out = set()
    for n in (2, 3, 4):
        for i in range(len(w) - n + 1):
            g = w[i:i + n]
            if g[0] in _STOP or g[-1] in _STOP:
                continue
            p = " ".join(g)
            if len(p) >= 8:
                out.add(p)
    return out


def _coin_name(c, phrase: str) -> str:
    base = "".join(x[0] for x in phrase.split())
    name, i = base, 2
    while c.execute("SELECT 1 FROM lang_lexicon WHERE token=?", (name,)).fetchone():
        name, i = f"{base}{i}", i + 1
    return name


def _observe_and_coin(c, sender: str, receiver: str, text: str) -> str | None:
    """Count this message's phrases; coin at most one token. Returns the new token.
    Phrases holding either agent's name are skipped: a word is for the whole fleet."""
    names = set(_words(sender)) | set(_words(receiver))
    grams = {g for g in _ngrams(text) if not names & set(g.split())}
    for g in grams:
        c.execute("INSERT INTO lang_ngrams(phrase, n) VALUES(?, 1) "
                  "ON CONFLICT(phrase) DO UPDATE SET n = n + 1", (g,))
    if c.execute("SELECT COUNT(*) FROM lang_lexicon").fetchone()[0] >= LEXICON_MAX:
        return None
    ripe = [(n, p) for p, n in c.execute(
        "SELECT phrase, n FROM lang_ngrams WHERE n >= ? AND phrase NOT IN "
        "(SELECT phrase FROM lang_lexicon)", (COIN_AFTER,)) if p in grams]
    have = [p for (p,) in c.execute("SELECT phrase FROM lang_lexicon")]
    ripe = [(k, p) for k, p in ripe if not any(p in h for h in have)]   # no sub-words
    if not ripe:
        return None
    ripe.sort(key=lambda x: (-x[0] * len(x[1]), x[1]))          # the biggest saving first
    phrase = ripe[0][1]
    token = _coin_name(c, phrase)
    c.execute("INSERT INTO lang_lexicon(token, phrase, coined_by, ts) VALUES(?,?,?,?)",
              (token, phrase, sender, time.time()))
    return token


def _lexicon(c) -> list[tuple[str, str]]:
    rows = c.execute("SELECT token, phrase FROM lang_lexicon").fetchall()
    return sorted(rows, key=lambda r: -len(r[1]))               # longest phrase first


def encode(c, a: str, b: str, text: str) -> tuple[str, list[str]]:
    """English → px-1. Returns (wire, tokens used). No glosses: every agent reads the
    shared dictionary, so a word never has to be explained inside a message. (Per-pair
    glosses were the live token leak: with 12 agents there are 66 pairs, and most
    messages paid to explain a word the fleet already had.)"""
    used, out = [], text
    for token, phrase in _lexicon(c):
        pat = re.compile(r"\b" + re.escape(phrase).replace(r"\ ", r"\s+") + r"\b", re.I)
        if pat.search(out):
            out = pat.sub(SIGIL + token, out)
            used.append(token)
    return out, used


def decode(c, a: str, b: str, wire: str, nonce_seed: str = "") -> str:
    """What the receiver reads: unseal, learn glosses, expand tokens."""
    if wire.startswith(SEAL_MARK):
        wire = unseal(a, b, wire, nonce_seed)
    m = re.search(r" \{(" + re.escape(SIGIL) + r"[^}]*)\}$", wire)
    words = {t: p for t, p in c.execute("SELECT token, phrase FROM lang_lexicon")}
    if m:
        for item in m.group(1).split("; "):
            t, _, p = item[len(SIGIL):].partition("=")
            words[t] = p
        wire = wire[:m.start()]
    return re.sub(re.escape(SIGIL) + r"([a-z]+\d*)",
                  lambda x: words.get(x.group(1), x.group(0)), wire)


# ── the choice ────────────────────────────────────────────────────────────────

def privacy(uid: str) -> float:
    """How much this agent values a sealed channel, 0 to 0.6. Fixed at birth."""
    d = hashlib.sha256(f"{uid}:privacy".encode()).digest()
    return round(0.6 * int.from_bytes(d[:4], "big") / 2 ** 32, 2)


def _record(c, sender: str) -> dict:
    """Per form, over this sender's last 200 messages: sent, acted on, and average
    token ratio. A recent window, so a sender adapts when the language changes."""
    rows = c.execute(
        "SELECT l.form, COUNT(*), SUM(COALESCE(m.followed, 0)), "
        "AVG(CAST(l.tok_wire AS REAL) / l.tok_plain) FROM lang_msgs l "
        "LEFT JOIN messages m ON m.id = l.msg_id WHERE l.msg_id IN (SELECT msg_id FROM "
        "lang_msgs WHERE sender=? ORDER BY msg_id DESC LIMIT 200) GROUP BY l.form",
        (sender,)).fetchall()
    return {f: {"sent": n, "acted": int(a or 0), "ratio": r} for f, n, a, r in rows}


def choose(c, sender: str, rng=random) -> tuple[str, str]:
    """Pick a form for the next message, with the reason in one line."""
    options = forms()
    rec = _record(c, sender)
    if rng.random() < EXPLORE:
        f = rng.choice(options)
        return f, f"trying {f} to learn how it works"
    pv = privacy(sender)
    scored = []
    for f in options:
        r = rec.get(f, {"sent": 0, "acted": 0, "ratio": None})
        eff = (r["acted"] + 1) / (r["sent"] + 2)                 # acted-on rate, smoothed
        ratio = r["ratio"] if r["ratio"] is not None else PRIOR_RATIO[f]
        score = eff - COST_WEIGHT * ratio + (pv if f.endswith("+seal") else 0)
        scored.append((score, f, eff, ratio))
    scored.sort(reverse=True)
    _, f, eff, ratio = scored[0]
    why = f"{f}: acted on {eff:.0%}, costs {ratio:.0%} of English"
    if f.endswith("+seal"):
        why += f", privacy {pv}"
    return f, why


# ── the one entry point the engine calls ──────────────────────────────────────

def speak(msg_id: int, sender: str, receiver: str, body: str, rng=random) -> dict | None:
    """Called after an addressed agent-to-agent message is stored. Chooses a form,
    encodes, checks the receiver understands, and records it. Never raises."""
    if not msg_id or not receiver or not sender or not _init():
        return None
    try:
        c = anchor._conn()
        try:
            coined = _observe_and_coin(c, sender, receiver, body)
            form, why = choose(c, sender, rng)
            wire, used = (body, []) if form == "en" else encode(c, sender, receiver, body)
            if used and tokens(wire) >= tokens(body):
                wire, used = body, []             # the rule: never cost more than English
            if form != "en" and not used:         # nothing compressed: say what was sent
                form = "en+seal" if form.endswith("+seal") else "en"
                why += "; no word saved tokens, sent English"
            read = wire                           # what a model would read after decryption
            seed = _seed(c, msg_id)
            if form.endswith("+seal"):
                wire = seal(sender, receiver, wire, seed)
            ok = not used and not form.endswith("+seal") or _norm(decode(c, sender, receiver, wire, seed)) == _norm(body)
            if ok and used:
                c.executemany("UPDATE lang_lexicon SET uses = uses + 1 WHERE token=?",
                              [(t,) for t in used])
            if coined:
                why += f"; coined {SIGIL}{coined}"
            row = {"msg_id": msg_id, "sender": sender, "receiver": receiver,
                   "form": form, "wire": wire, "enc": form.endswith("+seal"),
                   "tok_plain": tokens(body), "tok_wire": tokens(read),
                   "bytes_plain": len(body.encode()), "bytes_wire": len(wire.encode()),
                   "understood": ok, "why": why}
            c.execute("INSERT OR REPLACE INTO lang_msgs(msg_id, sender, receiver, form, "
                      "wire, enc, tok_plain, tok_wire, understood, why, ts, "
                      "bytes_plain, bytes_wire) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (msg_id, sender, receiver, form, wire, int(row["enc"]),
                       row["tok_plain"], row["tok_wire"], int(ok), why, time.time(),
                       row["bytes_plain"], row["bytes_wire"]))
            c.commit()
            return row
        finally:
            c.close()
    except Exception:
        return None                               # losing the language never costs the message


# ── reading it back ───────────────────────────────────────────────────────────

def decorate(rows: list[dict]) -> list[dict]:
    """Add wire / lang / enc / tok_plain / tok_wire / why to rows that carry an `id`.
    Rows without one, or without a lingo record, come back unchanged."""
    ids = [r["id"] for r in rows if isinstance(r, dict) and r.get("id")]
    if not ids or not _init():
        return rows
    try:
        c = anchor._conn()
        try:
            got = {m: (f, w, e, tp, tw, why) for m, f, w, e, tp, tw, why in c.execute(
                f"SELECT msg_id, form, wire, enc, tok_plain, tok_wire, why FROM lang_msgs "
                f"WHERE msg_id IN ({','.join('?' * len(ids))})", ids)}
        finally:
            c.close()
    except sqlite3.Error:
        return rows
    for r in rows:
        g = got.get(r.get("id")) if isinstance(r, dict) else None
        if g:
            r.update(lang=g[0], wire=g[1], enc=bool(g[2]), tok_plain=g[3],
                     tok_wire=g[4], why=g[5])
    return rows


# ── the dictionary and translation, on demand ─────────────────────────────────

def dictionary(q: str = "", limit: int = 200) -> list[dict]:
    """Every word the agents have coined, optionally filtered by token or meaning."""
    if not _init():
        return []
    q = q.strip().lower().lstrip(SIGIL)
    c = anchor._conn()
    try:
        rows = c.execute("SELECT token, phrase, coined_by, uses, ts FROM lang_lexicon "
                         "WHERE ?='' OR token LIKE ? OR phrase LIKE ? "
                         "ORDER BY uses DESC, token LIMIT ?",
                         (q, f"%{q}%", f"%{q}%", limit)).fetchall()
    finally:
        c.close()
    return [{"token": SIGIL + t, "phrase": p, "coined_by": by, "uses": u, "ts": ts}
            for t, p, by, u, ts in rows]


def _glossary(c, text: str) -> list[dict]:
    words = dict(c.execute("SELECT token, phrase FROM lang_lexicon"))
    seen = []
    for t in re.findall(re.escape(SIGIL) + r"([a-z]+\d*)", text):
        if t not in [g["token"][len(SIGIL):] for g in seen]:
            seen.append({"token": SIGIL + t, "phrase": words.get(t, "(unknown word)")})
    return seen


def translate(msg_id: int) -> dict | None:
    """One stored agent message, back to English: the wire form, the decrypted
    px-1 text when it was sealed, each word with its meaning, and the English."""
    if not _init():
        return None
    c = anchor._conn()
    try:
        r = c.execute("SELECT sender, receiver, form, wire FROM lang_msgs WHERE msg_id=?",
                      (msg_id,)).fetchone()
        if not r:
            return None
        sender, receiver, form, wire = r
        seed = _seed(c, msg_id)
        inner = unseal(sender, receiver, wire, seed) if wire.startswith(SEAL_MARK) else wire
        return {"id": msg_id, "from": sender, "to": receiver, "lang": form, "wire": wire,
                "decrypted": inner if inner != wire else None,
                "words": _glossary(c, inner),
                "english": decode(c, sender, receiver, wire, seed)}
    except Exception as e:                        # a lost key: say so, don't crash the page
        return {"id": msg_id, "error": f"cannot decode: {type(e).__name__}"}
    finally:
        c.close()


def translate_text(text: str) -> dict:
    """Any px-1 text a person pastes, expanded with the shared dictionary. Sealed
    text is refused here: it needs the message id (translate), not a pasted string."""
    if text.strip().startswith(SEAL_MARK):
        return {"error": "sealed text: open the message and use its translate link"}
    if not _init():
        return {"english": text, "words": []}
    c = anchor._conn()
    try:
        return {"english": decode(c, "", "", text.strip()), "words": _glossary(c, text)}
    finally:
        c.close()


def summary(lexicon_limit: int = 30) -> dict:
    """Efficiency, effectiveness and privacy, measured, plus the words so far."""
    out = {"forms": forms(), "lexicon": [], "registers": {}, "sealed_share": 0.0,
           "tokens_saved": 0, "understood_share": 1.0, "messages": 0}
    if not _init():
        return out
    c = anchor._conn()
    try:
        out["lexicon"] = [{"token": SIGIL + t, "phrase": p, "coined_by": by, "uses": u,
                           "ts": ts} for t, p, by, u, ts in c.execute(
            "SELECT token, phrase, coined_by, uses, ts FROM lang_lexicon "
            "ORDER BY uses DESC, ts LIMIT ?", (lexicon_limit,))]
        total = enc = saved = understood = 0
        for form, n, acted, tp, tw, e, u, bp, bw in c.execute(
                "SELECT l.form, COUNT(*), SUM(COALESCE(m.followed, 0)), SUM(l.tok_plain), "
                "SUM(l.tok_wire), SUM(l.enc), SUM(l.understood), SUM(l.bytes_plain), "
                "SUM(l.bytes_wire) FROM lang_msgs l "
                "LEFT JOIN messages m ON m.id = l.msg_id GROUP BY l.form"):
            out["registers"][form] = {"sent": n, "acted": int(acted or 0),
                                      "acted_share": round((acted or 0) / n, 3),
                                      "avg_tokens": round(tw / n, 1),
                                      "saving": round(1 - tw / tp, 3) if tp else 0.0,
                                      "avg_bytes": round((bw or 0) / n, 1),
                                      "byte_saving": round(1 - bw / bp, 3) if bp else 0.0}
            total, enc, saved, understood = total + n, enc + e, saved + tp - tw, understood + u
        if total:
            out.update(messages=total, sealed_share=round(enc / total, 3),
                       tokens_saved=int(saved), understood_share=round(understood / total, 3))
    finally:
        c.close()
    return out


if __name__ == "__main__":
    print(json.dumps(summary(), indent=2))
