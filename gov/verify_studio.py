"""Acceptance checks for the studio (gov/studio.py): agents build web apps of their
own choice, fixed checks are the oracle, and a served app is sandboxed.

No model is called: studio.CHAT is replaced by scripted replies.
Run:  python3 gov/verify_studio.py
"""

import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

_TMP = tempfile.mkdtemp(prefix="studio-verify-")
os.environ["GOV_DATA_DIR"] = _TMP                 # before any gov import: a private record
os.environ.setdefault("IMPROVE", "0")
os.environ.setdefault("MECHANIC_WATCH", "0")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import studio as ST                                # noqa: E402

PASS, FAIL = "\033[32mPASS\033[0m", "\033[31mFAIL\033[0m"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"  [{PASS if ok else FAIL}] {name}" + (f"  — {detail}" if detail else ""))


GOOD = """<!doctype html><html><head><title>Dice</title><style>body{font:16px sans-serif}</style></head>
<body><h1>Dice</h1><button id=b>Roll</button><p id=o></p>
<script>document.getElementById('b').onclick=()=>{document.getElementById('o').textContent=1+Math.floor(Math.random()*6)}</script>
</body></html>"""
NET = GOOD.replace("Math.floor(Math.random()*6)", "0;fetch('https://evil.example/x')")
REMOTE = GOOD.replace("<style>", '<script src="https://cdn.example/lib.js"></script><style>')
FRAME = GOOD.replace("<p id=o></p>", '<p id=o></p><iframe src="/api/state"></iframe>')
BROKEN_JS = GOOD.replace("=>{", "=>{{{")


def script(*replies):
    """A fake model: hands out the replies in order and records the prompts."""
    seen = []

    def chat(messages, max_tokens, purpose):
        seen.append((purpose, messages[-1]["content"]))
        r = replies[len(seen) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    return chat, seen


import anchor as _A                                # noqa: E402
_A.init()
import economy as _E                               # noqa: E402
_E.init()
ST.init()
ST._INIT["done"] = True
ST.DAILY_MAX = 100                                 # this suite builds more than a day's quota
import brain as _B                                 # noqa: E402
_MSG = _A.msg_send
_B.available = lambda: True                        # the offer path needs "a brain"; CHAT is scripted

print("\n— the oracle —")
ok, lines = ST.check(GOOD)
check("a small self-contained page passes every check", ok, "; ".join(lines))
check("a page that calls fetch() fails", not ST.check(NET)[0],
      next(l for l in ST.check(NET)[1] if l.startswith("fail")))
check("a page that loads an outside script fails", not ST.check(REMOTE)[0],
      next(l for l in ST.check(REMOTE)[1] if l.startswith("fail")))
check("a page that embeds a frame fails", not ST.check(FRAME)[0])
check("a page over the size limit fails", not ST.check(GOOD + "x" * ST.MAX_BYTES)[0])
check("an empty reply fails", not ST.check("")[0])
ok_js, lines_js = ST.check(BROKEN_JS)
if ST._node():
    check("a script syntax error fails (node --check in the no-network sandbox)", not ok_js,
          next((l for l in lines_js if "syntax" in l), ""))
else:
    check("with no node the script check says 'skip', never 'pass'",
          any(l.startswith("skip: script syntax") for l in lines_js))
check("a plain <a href> to the outside is a link, not a load",
      ST.check(GOOD.replace("<h1>Dice</h1>", '<h1><a href="https://example.com">Dice</a></h1>'))[0])

print("\n— one build, start to end —")
ST.CHAT, seen = script('{"build": true, "title": "Dice roller", "idea": "roll a die"}',
                       "```html\n" + GOOD + "\n```")
r = ST.build("dev-01", "test")
check("an agent that wants to build gets a done app", r.get("did") == "built", json.dumps(r)[:160])
a = ST.get(r.get("id", 0)) or {}
check("the record says done, with the checks and a URL",
      a.get("status") == "done" and a.get("url") == f"/apps/{a.get('id')}/" and a.get("checks"))
check("the served page is the built page, fences stripped", ST.app_html(a["id"]) == GOOD)
check("the build prompt states the no-network rules", "NO network" in seen[1][1])

print("\n— the agent chooses —")
ST.CHAT, _ = script('{"build": false, "reason": "busy gathering wood"}')
r = ST.build("dev-02")
check("an agent may decline; no app row is made", r.get("did") == "declined"
      and all(x["agent"] != "dev-02" for x in ST.apps()), r.get("reason", ""))

print("\n— bounded repair —")
ST.CHAT, seen = script('{"build": true, "title": "Weather", "idea": "live weather"}', NET, GOOD)
r = ST.build("dev-03")
check("a failed check gets one repair, and the repair can pass", r.get("did") == "built"
      and "fetch" in seen[2][1], json.dumps(r)[:120])
ST.CHAT, seen = script('{"build": true, "title": "Spy", "idea": "phone home"}', NET, NET, GOOD)
r = ST.build("dev-04")
check("a second failure ends the build as failed (no third try)", r.get("did") == "failed"
      and len(seen) == 3 and (ST.get(r["id"]) or {}).get("status") == "failed")
check("a failed app is never served", ST.app_html(r["id"]) is None)
ST.CHAT, _ = script('{"build": true, "title": "X", "idea": "y"}', RuntimeError("gateway down"))
r = ST.build("dev-05")
check("a model error ends the build as failed, with the reason",
      r.get("did") == "failed" and "gateway down" in (ST.get(r["id"]) or {}).get("note", ""))

_A.msg_send = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("record full"))
ST.CHAT, _ = script('{"build": true, "title": "Z", "idea": "z"}')
r = ST.build("dev-08")
_A.msg_send = _MSG
check("an error after the app is recorded still closes it as failed",
      r.get("did") == "error" and all(x["status"] != "idea" for x in ST.apps()))

print("\n— state machine —")
c = ST._conn()
c.execute("INSERT INTO apps(agent, title, idea, status, created, ts) VALUES('dev-06','Half','h','building',?,?)",
          (time.time(), time.time()))
c.commit()
stuck = c.execute("SELECT MAX(id) FROM apps").fetchone()[0]
c.close()
ST.init()
check("an app left open by a restart is closed as failed at boot",
      (ST.get(stuck) or {}).get("status") == "failed"
      and "restart" in (ST.get(stuck) or {}).get("note", ""))
done_id = next(x["id"] for x in ST.apps() if x["status"] == "done")
check("a human can remove an app; the file stays, the shelf hides it",
      ST.remove(done_id, "verify")["ok"] and ST.app_html(done_id) is None
      and all(x["id"] != done_id for x in ST.apps())
      and os.path.exists(os.path.join(ST.APPS_DIR, str(done_id), "index.html")))
check("removing an unknown app is refused", not ST.remove(99999)["ok"])
ST._LOCK.acquire()
check("one build at a time", ST.build("dev-07").get("did") == "busy")
ST._LOCK.release()

print("\n— the office read model —")
w = ST.workshop()
check("workshop() is newest first with the agreed keys",
      w and set(w[0]) == {"id", "agent", "title", "status", "ts", "url", "value"}
      and [x["ts"] for x in w] == sorted((x["ts"] for x in w), reverse=True))
check("only done apps carry a url", all(bool(x["url"]) == (x["status"] == "done") for x in w))

print("\n— the value matrix —")
ST.CHAT, _ = script('{"build": true, "title": "Tally", "idea": "count things"}', GOOD)
tally = ST.build("maker")["id"]
T0 = time.time()
ST.record_use(tally, "view", "visitor-a", now=T0)
ST.record_use(tally, "view", "visitor-a", now=T0 + 60)
ST.record_use(tally, "view", "visitor-b", now=T0)
ST.record_use(tally, "view", "visitor-a", now=T0 + 86400)
v = ST.values([tally])[tally]
check("a person counts once a day; reloads do not inflate the score",
      v["people"] == 2 and v["views"] == 3 and v["value"] == 2, json.dumps(v))
check("the builder using its own app counts for nothing",
      not ST.record_use(tally, "agent", "maker", "self") and ST.values([tally])[tally]["agents"] == 0)
before = next((r["contribution"] for r in _E.roster() if r["agent"] == "maker"), 0)
ST.CHAT, seen = script(f'{{"use": {tally}, "purpose": "count client requests per day"}}')
r = ST.build("user-1")
after = next(r2["contribution"] for r2 in _E.roster() if r2["agent"] == "maker")
check("an agent offered the studio sees others' apps and may choose to use one",
      r.get("did") == "used" and f"#{tally} 'Tally'" in seen[0][1], json.dumps(r)[:120])
check("a new agent user earns the builder contribution",
      after - before == ST.USE_CREDIT, f"{before} -> {after}")
ST.AGENT_COOLDOWN_S, _cd = 0, ST.AGENT_COOLDOWN_S
ST.CHAT, _ = script(f'{{"use": {tally}, "purpose": "again"}}')
ST.build("user-1")
check("the same agent using it again is counted once", ST.values([tally])[tally]["agents"] == 1
      and next(r2["contribution"] for r2 in _E.roster() if r2["agent"] == "maker") == after)
ST.AGENT_COOLDOWN_S = _cd
ST.CHAT, _ = script('{"use": 99999, "purpose": "ghost"}')
check("using an app that was not on the agent's shelf is not a use", ST.build("user-2").get("did") == "declined")
ST.CHAT, seen = script(f'{{"build": true, "title": "Tally plus", "idea": "tally with totals", "builds_on": {tally}}}',
                       GOOD.replace("Dice", "Tally plus"))
r = ST.build("user-3")
v = ST.values([tally])[tally]
check("an agent may build on another's app: it gets the code, the parent gets the credit",
      r.get("did") == "built" and "Start from app #" in seen[1][1] and GOOD in seen[1][1]
      and (ST.get(r["id"]) or {}).get("builds_on") == tally and v["builds_on"] == 1)
check("value = people + 3 x agents + 5 x built on",
      v["value"] == v["people"] + ST.AGENT_WEIGHT * v["agents"] + ST.BUILD_WEIGHT * v["builds_on"] == 2 + 3 + 5,
      json.dumps({k: v[k] for k in ("people", "agents", "builds_on", "value")}))
check("the shelf an agent sees puts the most valued app first", ST.shelf_for("nobody")[0]["id"] == tally)
check("workshop() carries each app's value", next(x for x in ST.workshop(50) if x["id"] == tally)["value"] == 10)

print("\n— when agents are offered the studio —")
check("an agent offered within its cool-down is not offered again",
      "dev-01" not in ST.eligible(["dev-01", "fresh-1"]) and "fresh-1" in ST.eligible(["dev-01", "fresh-1"]))
check("maybe_start waits for its turn", ST.maybe_start(ST.EVERY_TURNS - 1, ["fresh-1"]) is None)
_max = ST.DAILY_MAX
ST.DAILY_MAX = 0
check("the daily limit stops all offers", ST.eligible(["fresh-1"]) == [])
ST.DAILY_MAX = _max
ST.ENABLED = False
check("STUDIO=0 turns the studio off", ST.maybe_start(ST.EVERY_TURNS, ["fresh-1"]) is None)
ST.ENABLED = True

print("\n— serving: the console —")
import sim_console as SC                          # noqa: E402
from http.server import ThreadingHTTPServer       # noqa: E402
srv = ThreadingHTTPServer(("127.0.0.1", 0), SC.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
live = next(x["id"] for x in ST.apps() if x["status"] == "done"
            and x["value"]["people"] == 0 and ST.app_html(x["id"]) == GOOD)
with urllib.request.urlopen(f"{base}/apps/{live}/", timeout=10) as resp:
    csp = resp.headers.get("Content-Security-Policy", "")
    body = resp.read().decode()
check("a done app is served at /apps/<id>/", body == GOOD)
check("...and opening it counts one person in the matrix", ST.values([live]).get(live, {}).get("people") == 1)
check("...with a CSP sandbox: opaque origin, no network, nothing loaded from outside",
      csp.startswith("sandbox allow-scripts") and "allow-same-origin" not in csp
      and "connect-src 'none'" in csp and "default-src 'none'" in csp, csp[:90])
for path in (f"/apps/{done_id}/", "/apps/99999/", "/apps/../sim_console.py", "/apps/x/"):
    try:
        urllib.request.urlopen(base + path, timeout=10)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check(f"{path} is not served", code == 404, str(code))
with urllib.request.urlopen(f"{base}/api/apps", timeout=10) as resp:
    d = json.loads(resp.read())
check("/api/apps lists the shelf and the limits", d["apps"] and d["studio"]["daily_max"] == ST.DAILY_MAX)
with urllib.request.urlopen(f"{base}/apps", timeout=10) as resp:
    page = resp.read().decode()
check("the /apps page shows the value matrix", "Value matrix" in page and "matrix(a)" in page)
check("the /apps page is in the one nav and frames apps with sandbox=allow-scripts",
      'href="/apps"' in page and 'sandbox="allow-scripts' in page and "allow-same-origin" not in page)
srv.shutdown()

n, ok = len(results), sum(results)
print(f"\n{ok}/{n} passed")
sys.exit(0 if ok == n else 1)
