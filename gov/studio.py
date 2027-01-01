"""The studio: a sandbox where agents build small web apps of their own choosing.

An agent is offered the studio now and then. It decides whether it wants to build
anything, and what. If it does, one app goes through a fixed path:

    idea -> building -> testing -> done | failed        (and done -> removed by a human)

- An app is ONE self-contained HTML page (inline CSS and JS, no outside files).
- ``check()`` is the oracle. No model judges the app: fixed rules do (size, no
  network calls, no embedded frames) and, where ``node`` exists, a syntax check of
  every inline script in the same stripped, network-less subprocess the workers use.
- A failed check gets ONE repair attempt, then the app is failed (IX.8: bounded).
- The console serves a done app with a Content-Security-Policy ``sandbox`` header:
  the page gets an opaque origin (no console cookies, no /api access), and
  ``connect-src 'none'`` plus ``default-src 'none'`` mean it can load nothing and
  call nothing. The app cannot reach the network even if the check missed a call.
- Limits: builds per day, a cool-down per agent, and a cap on live apps. Nothing
  here is irreversible, so there is no human gate; a human can remove any app.

Value matrix. Every app is scored from what happened to it, never from an opinion:

    people     — distinct visitors who opened it (one per visitor per day)
    agents     — distinct OTHER agents who chose to use it when offered the studio
    builds_on  — apps by other agents built on top of it (its code was their start)
    value      = people + AGENT_WEIGHT * agents + BUILD_WEIGHT * builds_on

The builder is credited in the economy for each new agent user and each build on
its app, so an app others use earns more than an app nobody opens. Self-use counts
nowhere. An agent's "use" is the purpose it states for the app: agents read apps,
they do not run them, and the record says so.

``workshop()`` is the read model for the 2.0 office (gov/v2): newest first,
{id, agent, title, status, ts, url, value}.
"""

import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import anchor                                    # noqa: E402
import brain                                     # noqa: E402
import workspace                                 # noqa: E402
import economy                                   # noqa: E402

ENABLED = os.environ.get("STUDIO", "1").strip() != "0"
EVERY_TURNS = int(os.environ.get("STUDIO_EVERY_TURNS", "100"))   # how often an agent is offered the studio
DAILY_MAX = int(os.environ.get("STUDIO_DAILY_MAX", "8"))         # builds started per 24 h, all agents
AGENT_COOLDOWN_S = 6 * 3600                      # one offer per agent per 6 h
MAX_LIVE = 40                                    # apps kept at once (done, not removed)
MAX_BYTES = 150_000                              # one page, not a bundle
BUILD_TIMEOUT_S = 240                            # model time for one whole build
STATUSES = ("idea", "building", "testing", "done", "failed", "removed")
OPEN = ("idea", "building", "testing")
AGENT_WEIGHT = 3                                 # one other agent using it = 3 people
BUILD_WEIGHT = 5                                 # one app built on it = 5 people
USE_CREDIT = 30                                  # builder's contribution per new agent user
BUILD_CREDIT = 60                                # ...and per app another agent built on it
SHELF_SHOWN = 8                                  # apps an agent sees when offered the studio

# What the agents' world is, in one sentence, told to an agent offered the studio. The
# world that runs the agents may set it (Phoenix 2.0 is a content and marketing agency,
# not the old settlement); STUDIO_CONTEXT overrides the default.
CONTEXT = os.environ.get("STUDIO_CONTEXT", "").strip() or (
    "Phoenix is a content and marketing agency: clients send briefs (posts, emails, landing "
    "pages) and agents draft, review and deliver them. Apps that help that work, such as "
    "marketing calculators, copy tools or landing-page widgets, are welcome, but the choice "
    "is yours.")
CHAT = None                                      # replaceable: (messages, max_tokens, purpose) -> str


def _data_dir() -> str:
    d = os.environ.get("GOV_DATA_DIR", "").strip()
    if d:
        try:
            os.makedirs(d, exist_ok=True)
            if os.access(d, os.W_OK):
                return d
        except OSError:
            pass
    return HERE


DB = os.path.join(_data_dir(), "studio.sqlite")
APPS_DIR = os.path.join(_data_dir(), "apps")
_LOCK = threading.Lock()                         # one build at a time, in this process
_RUNNING = {"agent": "", "since": 0.0}


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB, timeout=5.0)
    c.execute("PRAGMA busy_timeout=5000")
    return c


def init() -> None:
    c = _conn()
    try:
        c.execute("CREATE TABLE IF NOT EXISTS apps("
                  "id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, title TEXT, idea TEXT, "
                  "status TEXT, created REAL, ts REAL, note TEXT DEFAULT '', "
                  "size INT DEFAULT 0, checks TEXT DEFAULT '[]')")
        cols = [r[1] for r in c.execute("PRAGMA table_info(apps)").fetchall()]
        if "builds_on" not in cols:
            c.execute("ALTER TABLE apps ADD COLUMN builds_on INT DEFAULT 0")
        # kind: 'view' (a person opened it) | 'agent' (an agent used it) | 'build' (built on it)
        c.execute("CREATE TABLE IF NOT EXISTS uses(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                  "app_id INT, kind TEXT, who TEXT, detail TEXT DEFAULT '', day TEXT, ts REAL, "
                  "UNIQUE(app_id, kind, who, day))")
        c.execute("CREATE TABLE IF NOT EXISTS offers(agent TEXT PRIMARY KEY, ts REAL, "
                  "answer TEXT DEFAULT '')")
        # A build runs in one thread of one process. A restart ends it, so an app left
        # in an open state can never move again: close it, with the reason.
        c.execute("UPDATE apps SET status='failed', note='interrupted by a restart', ts=? "
                  "WHERE status IN ('idea','building','testing')", (time.time(),))
        c.commit()
    finally:
        c.close()


# ── the record ────────────────────────────────────────────────────────────────

def _set(app_id: int, **f) -> None:
    f["ts"] = time.time()
    cols = ", ".join(f"{k}=?" for k in f)
    c = _conn()
    try:
        c.execute(f"UPDATE apps SET {cols} WHERE id=?", (*f.values(), app_id))
        c.commit()
    finally:
        c.close()


def _row(r) -> dict:
    i, agent, title, idea, status, created, ts, note, size, checks, builds_on = r
    return {"id": i, "agent": agent, "title": title, "idea": idea, "status": status,
            "created": created, "ts": ts, "note": note, "size": size,
            "checks": json.loads(checks or "[]"), "builds_on": builds_on or 0,
            "url": f"/apps/{i}/" if status == "done" else ""}


def apps(limit: int = 50, include_removed: bool = False) -> list[dict]:
    c = _conn()
    try:
        q = ("SELECT id, agent, title, idea, status, created, ts, note, size, checks, builds_on FROM apps"
             + ("" if include_removed else " WHERE status!='removed'")
             + " ORDER BY ts DESC LIMIT ?")
        rows = [_row(r) for r in c.execute(q, (int(limit),)).fetchall()]
    finally:
        c.close()
    vals = values([r["id"] for r in rows])
    for r in rows:
        r["value"] = vals.get(r["id"], _EMPTY_VALUE)
    return rows


def get(app_id: int) -> dict | None:
    c = _conn()
    try:
        r = c.execute("SELECT id, agent, title, idea, status, created, ts, note, size, checks, "
                      "builds_on FROM apps WHERE id=?", (int(app_id),)).fetchone()
        return _row(r) if r else None
    finally:
        c.close()


def workshop(limit: int = 20) -> list[dict]:
    """The office's read model (agreed with the 2.0 view): newest first. `value` is
    the app's score from the value matrix (0 until someone uses it)."""
    return [{"id": a["id"], "agent": a["agent"], "title": a["title"], "status": a["status"],
             "ts": a["ts"], "url": a["url"], "value": a["value"]["value"]} for a in apps(limit)]


# ── the value matrix ──────────────────────────────────────────────────────────

_EMPTY_VALUE = {"people": 0, "views": 0, "agents": 0, "agent_uses": 0, "builds_on": 0,
                "value": 0, "used_by": [], "purposes": []}


def _day(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(now or time.time()))


def record_use(app_id: int, kind: str, who: str, detail: str = "",
               now: float | None = None) -> bool:
    """Record one use. Returns True if it was NEW (first of its kind for this user
    today); repeats are ignored so a reload loop cannot inflate the score. The
    builder's own uses are not recorded at all."""
    if kind not in ("view", "agent", "build"):
        raise ValueError(f"unknown use kind {kind!r}")
    a = get(app_id)
    if not a or a["status"] != "done" or (kind != "view" and who == a["agent"]):
        return False
    c = _conn()
    try:
        # an agent's or a build's use is counted once ever per user; a view once per day
        day = _day(now) if kind == "view" else "-"
        new = c.execute("INSERT OR IGNORE INTO uses(app_id, kind, who, detail, day, ts) "
                        "VALUES(?,?,?,?,?,?)", (app_id, kind, who[:40], detail[:240], day,
                                                now or time.time())).rowcount > 0
        c.commit()
    finally:
        c.close()
    if new and kind in ("agent", "build"):
        got = USE_CREDIT if kind == "agent" else BUILD_CREDIT
        try:
            economy.enlist(a["agent"])
            economy.credit(a["agent"], got)
        except Exception:                        # noqa: BLE001 — a credit never blocks a use
            pass
        verb = "uses" if kind == "agent" else "built on"
        anchor.record(-1, "studio", f"{who} {verb} app #{app_id} '{a['title']}' by "
                                    f"{a['agent']} (+{got} contribution): {detail[:100]}")
    return new


def values(ids: list[int] | None = None) -> dict[int, dict]:
    """The matrix: for each app, people, agents, builds on it, and the score."""
    c = _conn()
    try:
        q = "SELECT app_id, kind, who, detail FROM uses"
        args: list = []
        if ids is not None:
            if not ids:
                return {}
            q += f" WHERE app_id IN ({','.join('?' * len(ids))})"
            args = list(ids)
        rows = c.execute(q + " ORDER BY ts", args).fetchall()
    finally:
        c.close()
    acc: dict[int, dict] = {}
    for app_id, kind, who, detail in rows:
        v = acc.setdefault(app_id, {"people": set(), "views": 0, "agents": set(),
                                    "agent_uses": 0, "builds": set(), "purposes": []})
        if kind == "view":
            v["people"].add(who)
            v["views"] += 1
        elif kind == "agent":
            v["agents"].add(who)
            v["agent_uses"] += 1
            if detail:
                v["purposes"].append(f"{who}: {detail}")
        else:
            v["builds"].add(who)
    out = {}
    for app_id, v in acc.items():
        people, agents, builds = len(v["people"]), len(v["agents"]), len(v["builds"])
        out[app_id] = {"people": people, "views": v["views"], "agents": agents,
                       "agent_uses": v["agent_uses"], "builds_on": builds,
                       "value": people + AGENT_WEIGHT * agents + BUILD_WEIGHT * builds,
                       "used_by": sorted(v["agents"] | v["builds"]),
                       "purposes": v["purposes"][-5:]}
    return out


def shelf_for(agent: str, n: int = SHELF_SHOWN) -> list[dict]:
    """The done apps an agent sees when offered the studio: others' apps, best first."""
    rows = [a for a in apps(200) if a["status"] == "done" and a["agent"] != agent]
    rows.sort(key=lambda a: (-a["value"]["value"], -a["ts"]))
    return rows[:n]


def summary() -> dict:
    c = _conn()
    try:
        counts = dict(c.execute("SELECT status, COUNT(*) FROM apps GROUP BY status").fetchall())
        today = c.execute("SELECT COUNT(*) FROM apps WHERE created>?",
                          (time.time() - 86400,)).fetchone()[0]
    finally:
        c.close()
    return {"enabled": ENABLED, "counts": counts, "built_today": today, "daily_max": DAILY_MAX,
            "live": counts.get("done", 0), "max_live": MAX_LIVE, "max_bytes": MAX_BYTES,
            "every_turns": EVERY_TURNS, "building": _RUNNING["agent"] or None,
            "isolation": workspace.sandbox_mode(), "js_check": bool(_node())}


def app_html(app_id: int) -> str | None:
    """The page of a DONE app, or None. Only done apps are served."""
    a = get(app_id)
    if not a or a["status"] != "done":
        return None
    try:
        with open(os.path.join(APPS_DIR, str(a["id"]), "index.html"), encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def remove(app_id: int, actor: str = "console") -> dict:
    """A human takes an app off the shelf. The file is kept; only the status changes."""
    a = get(app_id)
    if not a:
        return {"ok": False, "error": "no such app"}
    if a["status"] in OPEN:
        return {"ok": False, "error": "the app is still being built"}
    _set(app_id, status="removed", note=f"removed by {actor}")
    anchor.record(-1, "operator", f"studio: app #{app_id} '{a['title']}' removed by {actor}")
    return {"ok": True, "id": app_id}


# ── the oracle ────────────────────────────────────────────────────────────────

_NET_JS = re.compile(r"\b(fetch\s*\(|XMLHttpRequest|WebSocket|EventSource|navigator\.sendBeacon|"
                     r"importScripts|import\s*\()")
_REMOTE = re.compile(r"^\s*(https?:)?//", re.I)


class _Scan(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.remote, self.frames, self.scripts = 0, [], [], []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.tags += 1
        if tag in ("iframe", "frame", "object", "embed"):
            self.frames.append(tag)
        for k, v in attrs:
            if k in ("src", "href", "action", "data", "poster") and v and _REMOTE.match(v):
                if not (tag == "a" and k == "href"):           # a plain link is not a load
                    self.remote.append(v[:80])
        if tag == "script":
            if any(k == "src" for k, _ in attrs):
                self.remote.append("external <script src>")
            self._in_script = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts[-1] += data


def _node() -> str | None:
    for p in ("node", "/opt/node22/bin/node", "/usr/bin/node"):
        try:
            if subprocess.run([p, "--version"], capture_output=True, timeout=10).returncode == 0:
                return p
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def check(html: str) -> tuple[bool, list[str]]:
    """Fixed rules decide if an app is fit to serve. Returns (ok, lines); each line
    starts with 'pass', 'fail' or 'skip' so the record says what was and wasn't checked."""
    out, ok = [], True

    def rule(good: bool, yes: str, no: str):
        nonlocal ok
        ok = ok and good
        out.append(("pass: " + yes) if good else ("fail: " + no))

    size = len(html.encode("utf-8"))
    rule(0 < size <= MAX_BYTES, f"size {size:,} bytes", f"size {size:,} bytes (limit {MAX_BYTES:,})")
    s = _Scan()
    try:
        s.feed(html)
        s.close()
    except Exception as e:                       # noqa: BLE001 — a broken page is a fail
        rule(False, "", f"HTML does not parse: {str(e)[:80]}")
        return False, out
    rule(s.tags >= 3, f"{s.tags} HTML elements", "no real HTML page")
    rule(not s.remote, "loads nothing from outside", "loads from outside: " + ", ".join(s.remote[:3]))
    rule(not s.frames, "no embedded frames", "embeds " + ", ".join(sorted(set(s.frames))))
    js = "\n;\n".join(s.scripts)
    hit = _NET_JS.search(js)
    rule(not hit, "makes no network calls", f"network call in script: {hit.group(0) if hit else ''}")
    node = _node()
    if not js.strip():
        out.append("skip: no script to check")
    elif not node:
        out.append("skip: script syntax not checked (no node on this host)")
    else:
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "app.js")
            with open(p, "w", encoding="utf-8") as f:
                f.write(js)
            prefix, _mode = workspace._sandbox()
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": d, "LANG": "C.UTF-8"}
            try:
                proc = subprocess.run(prefix + [node, "--check", p], cwd=d, env=env,
                                      capture_output=True, text=True, timeout=30)
                err = (proc.stderr.strip().splitlines() or [""])
                rule(proc.returncode == 0, "script syntax ok",
                     "script syntax error: " + next((l for l in err if "Error" in l), err[-1])[:120])
            except (OSError, subprocess.SubprocessError) as e:
                out.append(f"skip: script check could not run ({type(e).__name__})")
    return ok, out


# ── one build ─────────────────────────────────────────────────────────────────

def _chat(messages: list, max_tokens: int, purpose: str) -> str:
    if CHAT:
        return CHAT(messages, max_tokens, purpose)
    return brain._chat(messages, max_tokens, 0.7, purpose)


def _json_reply(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        v = json.loads(m.group(0))
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _strip_fences(text: str) -> str:
    t = (text or "").strip()
    m = re.search(r"```(?:html)?\s*\n(.*?)```", t, re.S)
    return (m.group(1) if m else t).strip()


RULES = ("One self-contained HTML file: all CSS in <style>, all JavaScript in <script>. "
         "It runs with NO network: no fetch, no XMLHttpRequest, no WebSocket, no external "
         "scripts, fonts, images or links to load. No iframes. Use inline SVG, canvas or CSS "
         f"for visuals. Under {MAX_BYTES // 1000} KB. It must work on a phone.")


def offer(agent: str, context: str = "") -> dict:
    """Offer the studio to one agent. The agent chooses: build something, or not now."""
    shelf = shelf_for(agent)
    listing = "\n".join(f"  #{a['id']} '{a['title']}' by {a['agent']}: {a['idea']}" for a in shelf)
    prompt = (f"You are {agent}, an agent in Phoenix. {context}\n"
              "You have free time and a studio where you may build one small web app of your "
              "own choice: a tool, a toy, a visual, anything you think is worth making. You "
              "may also decline.\n" + RULES + "\n"
              + (f"Apps other agents already built:\n{listing}\n"
                 "You may USE one of them instead, if it serves a real purpose for your work, "
                 "or build a new app ON TOP of one (you get its code to start from).\n"
                 if shelf else "") +
              'Reply with JSON only, one of: {"build": true, "title": "...", "idea": "one sentence"'
              + (', "builds_on": <app id or 0>' if shelf else "") + '} '
              + ('or {"use": <app id>, "purpose": "what you use it for, one sentence"} ' if shelf else "")
              + 'or {"build": false, "reason": "..."}')
    reply = _json_reply(_chat([{"role": "user", "content": prompt}], 300, "studio-idea"))
    reply["_shelf"] = [a["id"] for a in shelf]
    c = _conn()
    try:
        c.execute("INSERT INTO offers(agent, ts, answer) VALUES(?,?,?) ON CONFLICT(agent) "
                  "DO UPDATE SET ts=excluded.ts, answer=excluded.answer",
                  (agent, time.time(), json.dumps({k: v for k, v in reply.items()
                                                   if not k.startswith("_")})[:500]))
        c.commit()
    finally:
        c.close()
    return reply


def build(agent: str, context: str = "") -> dict:
    """The whole path for one agent: offer, idea, build, test, done or failed."""
    if not _LOCK.acquire(blocking=False):
        return {"agent": agent, "did": "busy", "reason": f"{_RUNNING['agent']} is building"}
    _RUNNING.update(agent=agent, since=time.time())
    try:
        with brain.time_budget(BUILD_TIMEOUT_S):
            return _build(agent, context)
    except Exception as e:                       # noqa: BLE001 — a build never kills its caller
        return {"agent": agent, "did": "error", "reason": str(e)[:200]}
    finally:
        _RUNNING.update(agent="", since=0.0)
        _LOCK.release()


def _build(agent: str, context: str) -> dict:
    init_once()
    try:
        choice = offer(agent, context)
    except Exception as e:                       # noqa: BLE001
        return {"agent": agent, "did": "error", "reason": f"no answer: {str(e)[:160]}"}
    shelf = choice.get("_shelf") or []
    try:
        use_id = int(choice.get("use") or 0)
    except (TypeError, ValueError):
        use_id = 0
    if use_id and use_id in shelf:
        purpose = re.sub(r"\s+", " ", str(choice.get("purpose") or ""))[:200]
        new = record_use(use_id, "agent", agent, purpose)
        u = get(use_id) or {}
        if new:
            anchor.msg_send("all", agent, f"I'm using {u.get('agent')}'s app '{u.get('title')}': "
                                          f"{purpose}", to=u.get("agent", ""), intent="notify")
        return {"agent": agent, "did": "used", "id": use_id, "purpose": purpose, "new": new}
    if not choice.get("build"):
        why = str(choice.get("reason") or "no reason given")[:160]
        anchor.record(-1, "studio", f"{agent} declined the studio: {why}")
        return {"agent": agent, "did": "declined", "reason": why}
    title = re.sub(r"\s+", " ", str(choice.get("title") or "untitled"))[:60]
    idea = re.sub(r"\s+", " ", str(choice.get("idea") or ""))[:240]
    try:
        base = int(choice.get("builds_on") or 0)
    except (TypeError, ValueError):
        base = 0
    base = base if base in shelf else 0

    now = time.time()
    c = _conn()
    try:
        app_id = c.execute("INSERT INTO apps(agent, title, idea, status, created, ts, builds_on) "
                           "VALUES(?,?,?,'idea',?,?,?)",
                           (agent, title, idea, now, now, base)).lastrowid
        c.commit()
    finally:
        c.close()
    try:
        return _make(agent, app_id, title, idea, base)
    except Exception as e:                       # noqa: BLE001 — never leave an app open
        _set(app_id, status="failed", note=f"build error: {type(e).__name__}: {str(e)[:140]}")
        raise


def _make(agent: str, app_id: int, title: str, idea: str, base: int = 0) -> dict:
    anchor.msg_send("all", agent, f"I'm building an app in the studio: {title}. {idea}",
                    intent="notify")
    anchor.record(-1, "studio", f"{agent} started app #{app_id}: {title}")

    _set(app_id, status="building")
    start = app_html(base) if base else None
    ask = (f"You are {agent}. Build your app '{title}': {idea}\n{RULES}\n"
           + (f"Start from app #{base}, which another agent built:\n{start[:40000]}\n"
              if start else "") +
           "Reply with ONLY the complete HTML file, starting with <!doctype html>.")
    msgs = [{"role": "user", "content": ask}]
    html, lines, ok = "", [], False
    for attempt in (1, 2):                       # one build, at most one repair
        try:
            html = _strip_fences(_chat(msgs, 6000, "studio-build"))
        except Exception as e:                   # noqa: BLE001
            _set(app_id, status="failed", note=f"build call failed: {str(e)[:160]}")
            anchor.record(-1, "studio", f"{agent}'s app #{app_id} failed: no build")
            return {"agent": agent, "did": "failed", "id": app_id, "reason": str(e)[:200]}
        _set(app_id, status="testing", size=len(html.encode("utf-8")))
        ok, lines = check(html)
        if ok or attempt == 2:
            break
        _set(app_id, status="building", checks=json.dumps(lines))
        msgs += [{"role": "assistant", "content": html[:20000]},
                 {"role": "user", "content": "The studio's checks failed:\n"
                  + "\n".join(l for l in lines if l.startswith("fail")) +
                  "\nFix them. Reply with ONLY the complete corrected HTML file."}]

    if not ok:
        _set(app_id, status="failed", checks=json.dumps(lines),
             note="failed the checks after one repair")
        anchor.record(-1, "studio", f"{agent}'s app #{app_id} '{title}' failed the checks")
        return {"agent": agent, "did": "failed", "id": app_id, "checks": lines}

    d = os.path.join(APPS_DIR, str(app_id))
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    _set(app_id, status="done", checks=json.dumps(lines), size=len(html.encode("utf-8")))
    anchor.record(-1, "studio", f"{agent} finished app #{app_id}: {title}")
    anchor.career_add(agent, -1, "studio", f"built app #{app_id}: {title}")
    if base:
        record_use(base, "build", agent, f"app #{app_id}: {title}")
    anchor.msg_send("all", agent, f"My app '{title}' is ready: /apps/{app_id}/", intent="notify")
    return {"agent": agent, "did": "built", "id": app_id, "title": title, "checks": lines}


# ── when agents get the offer ─────────────────────────────────────────────────

_INIT = {"done": False}


def init_once() -> None:
    if not _INIT["done"]:
        init()
        _INIT["done"] = True


def eligible(candidates: list[str], now: float | None = None) -> list[str]:
    """Agents who may be offered the studio now: limits first, then cool-downs."""
    init_once()
    now = now or time.time()
    s = summary()
    if s["built_today"] >= DAILY_MAX or s["live"] >= MAX_LIVE:
        return []
    c = _conn()
    try:
        last = dict(c.execute("SELECT agent, ts FROM offers").fetchall())
    finally:
        c.close()
    return [a for a in candidates if now - last.get(a, 0) >= AGENT_COOLDOWN_S]


def maybe_start(turn: int, candidates: list[str], context: str = "") -> str | None:
    """Called by the world's driver each turn. Every EVERY_TURNS turns, one eligible
    agent (chosen at random) is offered the studio, in a background thread so the
    world never waits on a build. Returns the agent's name, or None."""
    if not ENABLED or turn <= 0 or turn % EVERY_TURNS or _LOCK.locked():
        return None
    if not brain.available():
        return None
    pool = eligible(candidates)
    if not pool:
        return None
    agent = random.choice(pool)
    threading.Thread(target=build, args=(agent, context), daemon=True).start()
    return agent
