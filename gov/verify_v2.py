"""verify_v2 — Phoenix 2.0, the office at /v2.

Part 1 tests gov/office.py as pure functions (no world needed).
Part 2 boots the real console on a spare port with a throwaway data dir and checks
/v2, /api/v2/office and the vendored Three.js r188 engine, gzip included.

    python3 gov/verify_v2.py
"""
import gzip
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import office  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


print("office.py — the feed and the payload")
internal = [
    {"sender": "vil-01 → vil-02", "body": "vil-02, shift to food", "ts": 10.0},
    {"sender": "Board vote", "body": "create vil-03 — Prudence: yes (x), Growth: yes (y), Ledger: no (z) → APPROVED 2/3", "ts": 11.0},
    {"sender": "Prudence", "body": "Watch the spend.", "ts": 12.0},
    {"sender": "Chief Governor", "body": "Directive: press on.", "ts": 13.0},
    {"sender": "vil-02 → vil-01", "body": "acting on your tip", "ts": 14.0,
     "wire": "§f+", "lang": "px-1", "enc": False, "tok_plain": 9, "tok_wire": 3, "why": "short and known"},
]
chief = [{"sender": "Chief Governor", "body": "Requesting your approval", "ts": 9.0},
         {"sender": "operator", "body": "ok", "ts": 15.0}]
broadcast = [{"sender": "operator", "body": "hello all", "ts": 16.0}]
recent = [{"from": "vil-01", "to": "vil-02", "ts": 10.0, "followed": True}]
f = office.feed(internal, chief, broadcast, recent)
check("feed is oldest first", [i["ts"] for i in f] == sorted(i["ts"] for i in f))
kinds = {i["ts"]: i["kind"] for i in f}
check("agent → agent is talk", kinds[10.0] == "talk" and f[1]["from"] == "vil-01" and f[1]["to"] == "vil-02")
check("followed tip is marked heard", f[1]["heard"] is True)
check("unfollowed tip is not heard", [i for i in f if i["ts"] == 14.0][0]["heard"] is False)
check("board vote", kinds[11.0] == "vote")
check("board seat", kinds[12.0] == "board")
check("governor directive", kinds[13.0] == "directive")
check("gate request goes to you", kinds[9.0] == "gate" and f[0]["to"] == "you")
check("your reply is human", kinds[15.0] == "human" and [i for i in f if i["ts"] == 15.0][0]["from"] == "you")
check("broadcast", kinds[16.0] == "broadcast")
w = [i for i in f if i["ts"] == 14.0][0]
check("own-language fields pass through", w.get("wire") == "§f+" and w.get("lang") == "px-1"
      and w.get("tok_wire") == 3 and w.get("lang_why") == "short and known")
check("plain rows carry no wire", "wire" not in f[1])

snap = {"turn": 5, "brain": "rule-based", "vision": {"name": "V", "progress": 40}, "goal_met": False,
        "world": {"food": 1, "wood": 2, "gold": 3, "age": "Stone Age", "extra": 9}, "spent": 10, "cap": 100,
        "units": [{"unit_id": "herald-01", "pending": {"action": "ADVANCE", "reversible": False}},
                  {"unit_id": "vil-01", "pending": {"action": "idle", "reversible": True}}],
        "agents": [{"uid": "vil-01", "role": "villager", "tier": 0, "task": "gather", "status": "idle",
                    "tokens": 1, "budget": 2, "contribution": 3, "health": 50, "overwork": False, "pending": True}],
        "roster": [{"agent": "vil-01", "alive": True}, {"agent": "vil-00", "alive": False}],
        "board": {"last": {"tally": "2/3"}}, "knowledge": {"facts": 7}, "dev_proposal": None, "cap_proposal": {"x": 1},
        "system": {"stall": None}}
careers = [{"gen": 1, "uid": "vil-01", "events": [{"turn": 1, "event": "born", "detail": "d", "ts": 1.0}]},
           {"gen": 1, "uid": "vil-00", "events": [{"turn": 1, "event": "born", "detail": "d", "ts": 1.0}]}]
p = office.payload(snap, f, decisions=[{"id": 1, "turn": 1, "actor": "director", "decision": "vil-01 → gather food",
                                        "why": "w", "derived_from": ["yield:food"], "authorized_by": "policy",
                                        "outcome": "", "ts": 2.0, "model": "x"}],
                   lessons=[{"id": 1, "lesson": "L"}], lessons_count=1, careers=careers,
                   tiers=[{"name": "villager", "promote_at": 600, "budget": 1}], workshop=[{"id": 1}], language=None)
check("only irreversible actions are at the gate", [g["unit_id"] for g in p["gate"]] == ["herald-01"])
check("retired counted", p["retired"] == 1)
check("world trimmed", set(p["world"]) == {"food", "wood", "gold", "age"})
check("decision keeps its inputs", p["decisions"][0]["derived_from"] == ["yield:food"] and "model" not in p["decisions"][0])
check("memory", p["memory"] == {"lessons": [{"id": 1, "lesson": "L"}], "count": 1, "facts": 7})
check("careers only for live agents", list(p["careers"]) == ["vil-01"])
check("tiers", p["tiers"] == [{"name": "villager", "promote_at": 600}])
check("proposals", p["proposals"] == {"development": False, "cap": True})
check("workshop and language pass through", p["workshop"] == [{"id": 1}] and p["language"] is None)
check("payload is JSON", bool(json.dumps(p)))

print("the live console — /v2")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
data = tempfile.mkdtemp(prefix="phx-v2-")
env = {**os.environ, "GOV_DATA_DIR": data, "PORT": str(port), "IMPROVE": "0"}
for k in ("BRAIN_API_KEY", "DEEPSEEK_API_KEY", "CONSOLE_TOKEN", "GITHUB_TOKEN"):
    env.pop(k, None)
proc = subprocess.Popen([sys.executable, os.path.join(HERE, "sim_console.py"), "--seed"], env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
base = f"http://127.0.0.1:{port}"


def get(path, headers=None):
    req = urllib.request.Request(base + path, headers=headers or {})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, dict(r.headers), r.read()


try:
    for _ in range(60):
        try:
            get("/healthz")
            break
        except Exception:
            time.sleep(0.5)
    time.sleep(7)                                   # let a couple of turns run
    st, h, body = get("/v2")
    check("/v2 serves the office", st == 200 and b"/pages/v2/office.js" in body and b"three.webgpu.js" in body)
    check("/v2 has a page title", "<title>Office — Phoenix 2.0</title>".encode() in body)
    st, h, body = get("/api/v2/office")
    d = json.loads(body)
    want = {"turn", "vision", "world", "spend", "agents", "board", "gate", "feed", "decisions", "memory",
            "careers", "tiers", "workshop", "language"}
    check("/api/v2/office has every section", want <= set(d), str(want - set(d)))
    check("agents are at work", len(d["agents"]) > 0)
    check("the feed has real messages", len(d["feed"]) > 0 and all("kind" in i for i in d["feed"]))
    check("payload stays small", len(body) < 200_000, str(len(body)))
    st, h, body = get("/pages/vendor/three-r188/three.core.js", {"Accept-Encoding": "gzip"})
    check("engine is gzipped", h.get("Content-Encoding") == "gzip" and b"REVISION = '188'" in gzip.decompress(body))
    st, h, body = get("/pages/vendor/three-r188/three.core.js")
    check("engine without gzip still works", "Content-Encoding" not in h and b"REVISION = '188'" in body)
    for f_ in ("three.webgpu.js", "three.nodes.js", "three.tsl.js", "addons/controls/OrbitControls.js"):
        st, h, body = get("/pages/vendor/three-r188/" + f_)
        check(f"vendored {f_}", st == 200 and len(body) > 1000)
    st, h, body = get("/pages/v2/office.css")
    check("stylesheet", st == 200 and h.get("Content-Type", "").startswith("text/css"))
    st, h, body = get("/")
    check("the classic console is untouched at /", st == 200)
finally:
    proc.terminate()
    proc.wait(10)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
