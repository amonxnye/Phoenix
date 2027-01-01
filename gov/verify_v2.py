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

print("office.py — the agency view")
snap2 = dict(snap, units=snap["units"])
items2 = office.feed([{"sender": "vil-01 → vil-02", "body": "vil-02, shift to food — food is short", "ts": 1.0},
                      {"sender": "vil-01 → vil-02", "body": "vil-02, review my draft of brief 3 (email for X): 40 words", "ts": 2.0},
                      {"sender": "Chief Governor", "body": "Directive: press toward 'Prosper into the Tool Age'", "ts": 3.0}], [], [], [])
ready = [{"unit_id": "brief-3", "brief_id": 3, "action": "Send it", "draft": "Subject: Hi", "checks": [], "writer": "vil-01", "reviewer": "vil-02"}]
p2 = office.payload(snap2, items2, decisions=[{"id": 1, "decision": "vil-01 → gather food", "why": "short"},
                                             {"id": 2, "decision": "vil-01 → write brief 3", "why": "lightest load"}],
                    jobs=[{"id": 3, "title": "Email: x", "status": "in review", "agent": "vil-01"}],
                    agency={"stats": {"goal": "Deliver 10 client briefs that pass the checklist", "progress": 30}, "ready": ready})
check("agency goal replaces the settlement's", p2["vision"]["name"].startswith("Deliver 10") and p2["vision"]["progress"] == 30)
check("settlement is reported, not lost", p2["settlement"] == {"vision": "V", "gate": 1, "paused": False})
check("drafts wait at the gate instead of the herald", [g["unit_id"] for g in p2["gate"]] == ["brief-3"])
check("settlement chatter is left out", [i["body"][:10] for i in p2["feed"]] == ["vil-02, re"])
check("settlement decisions are left out", [d["id"] for d in p2["decisions"]] == [2])
check("agency briefs pass through the job board", p2["jobs"]["items"][0]["status"] == "in review")
check("no agency: settlement view unchanged", p["settlement"] is None and p["vision"]["name"] == "V")
check("noise filter keeps agency words", not office.settlement_noise("vil-02, fix brief 4: length: 70 words") and
      office.settlement_noise("gather gold") and not office.settlement_noise("the goal"))

print("agency.py — the content agency world")
_adir = tempfile.mkdtemp(prefix="phx-agency-")
os.environ["GOV_DATA_DIR"] = _adir
os.environ["AGENCY_BRAIN"] = "0"
import anchor  # noqa: E402
import economy  # noqa: E402
import agency  # noqa: E402
anchor.init()
economy.init()
for a in ("vil-01", "vil-02", "vil-03"):
    economy.enlist(a)
b = {"id": 99, "kind": "email", "must": '["offer"]', "min_words": 10, "max_words": 30, "client": "Harbor Lane Bakery", "topic": "offer", "audience": "families"}
good = "Subject: Spring offer\n\nHi there. Our spring offer starts today at the bakery. Come by with the kids and try a fresh loaf. Could we save you a spot?"
res = {c["name"]: c["ok"] for c in agency.check(b, good)}
check("a good email passes every check", agency.passed(agency.check(b, good)), str(res))
check("missing word fails", not {c["name"]: c["ok"] for c in agency.check(b, good.replace("offer", "deal"))}["required words"])
check("cliché fails", not {c["name"]: c["ok"] for c in agency.check(b, good.replace("Hi there.", "I hope this finds you well."))}["no clichés"])
check("two questions fail", not {c["name"]: c["ok"] for c in agency.check(b, good + " Ready?")}["one question"])
check("a link fails", not {c["name"]: c["ok"] for c in agency.check(b, good + " www.x.com")}["no links"])
check("too long fails", not {c["name"]: c["ok"] for c in agency.check(b, good + " word" * 30)}["length"])
check("hard words fail the reading check", agency.grade("Notwithstanding organisational considerations, comprehensive documentation facilitates institutional accountability.") > 8)
agents = ["vil-01", "vil-02", "vil-03"]
for t in range(1, 40):
    agency.tick(t, agents)
st = agency.stats()
bl = agency.briefs()
check("briefs arrive from clients", st["total"] >= 3, str(st))
check("drafts reach the gate", len(agency.ready()) >= 1)
check("nothing is delivered without the human", st["delivered"] == 0)
check("back-pressure: at most MAX_WAITING drafts wait", len(agency.ready()) <= agency.MAX_WAITING)
check("every brief has a writer and a reviewer once drafted", all(x["agent"] for x in bl if x["status"] != "open"))
check("writer and reviewer differ", all(x["agent"] != x["reviewer"] for x in bl if x["reviewer"]))
msgs = anchor.msg_thread("internal", 200)
check("handoffs are addressed messages", any("review my draft of brief" in m["body"] and " → " in m["sender"] for m in msgs))
check("reviews are marked as acted on", any(r["followed"] for r in anchor.comm_recent(200)))
check("assignments are decisions with reasons", any(d["decision"].endswith(f"write brief {bl[0]['id']}") and d["why"] for d in anchor.reasons_top(200)))
r0 = agency.ready()[0]
before = {x["agent"]: x["contribution"] for x in economy.roster()}
out = agency.decide(r0["brief_id"], "approve", 40)
after = {x["agent"]: x["contribution"] for x in economy.roster()}
check("approval delivers", out["ok"] and agency.stats()["delivered"] == 1)
check("the writer is paid on delivery", after.get(r0["writer"], 0) > before.get(r0["writer"], 0), f"{before} {after}")
check("a delivered brief cannot be delivered twice", not agency.decide(r0["brief_id"], "approve")["ok"])
r1 = agency.ready()[0] if agency.ready() else None
if r1:
    check("asking for another draft sends it back", agency.decide(r1["brief_id"], "reject")["status"] == "drafting")
check("an unknown decision is refused", not agency.decide(1, "maybe")["ok"])
for t in range(41, 140):                      # a longer run, with the human approving as drafts arrive
    agency.tick(t, agents)
    for r in agency.ready():
        agency.decide(r["brief_id"], "approve", t)
bl = agency.briefs()
msgs = anchor.msg_thread("internal", 500)
check("work keeps flowing once the human approves", agency.stats()["delivered"] >= 8, str(agency.stats()))
check("some first drafts were sent back and fixed", any(x["revisions"] > 0 and x["status"] == "accepted" for x in bl) and
      any("fix brief" in m["body"] for m in msgs))
check("sent-back drafts become shared lessons", any(k["lesson"].startswith("Before review, check a") for k in anchor.skills_top(50)))
check("every delivered brief passed its checklist", all(x["checks_passed"] == x["checks_total"] > 0 for x in bl if x["status"] == "accepted"), str([(x["id"], x.get("checks_passed"), x.get("checks_total")) for x in bl]))

print("agency.py — with a real (chatty) model")
check("clean() strips a preamble, bold and quotes", agency.clean('Sure! Here is your email:\n\n"**Subject:** Spring offer\n\nHi."') == "Subject: Spring offer\n\nHi.",
      repr(agency.clean('Sure! Here is your email:\n\n"**Subject:** Spring offer\n\nHi."')))
check("clean() drops think blocks and fences", agency.clean("<think>plan</think>```\nHello there.\n```") == "Hello there.")
import types  # noqa: E402
_calls = []
def _bad_chat(msgs, *a, **k):                 # a model that never meets the word range
    _calls.append(msgs[0]["content"])
    return "Here is the draft:\n**Subject:** A very long subject line for this\n\nToo short?"
sys.modules["brain"] = types.SimpleNamespace(available=lambda: True, _chat=_bad_chat)
os.environ["AGENCY_BRAIN"] = "1"
for r in agency.ready():                      # clear the gate so new briefs arrive
    agency.decide(r["brief_id"], "approve", 140)
before = {x["id"] for x in agency.briefs(500)}
for t in range(141, 200):
    agency.tick(t, agents)
    for r in agency.ready():
        agency.decide(r["brief_id"], "approve", t)
new_b = [x for x in agency.briefs(500) if x["id"] not in before]
check("the model was asked, with the failed checks fed back", any("failed review on" in c for c in _calls) and len(_calls) > 3)
check("a bad model cannot sink a brief: the writer's last draft falls back to the template",
      new_b and all(x["status"] != "rejected" for x in new_b), str([(x["id"], x["status"], x["revisions"]) for x in new_b]))
check("a template draft is marked as such at the desk", any(r["source"] == "template" for r in agency.ready()) or
      any(x["status"] == "accepted" for x in new_b), str([r.get("source") for r in agency.ready()]))
_r = agency._rows()
check("every drafted brief records who wrote it", all(b["source"] in ("model", "template") for b in _r if b["draft"]))
del sys.modules["brain"]
os.environ["AGENCY_BRAIN"] = "0"
for t in range(200, 240):                     # nobody approves: the agency pauses and says so
    agency.tick(t, agents)
st = agency.stats()
check("with drafts piling up, new briefs pause and the reason is stated",
      st["waiting"] >= agency.MAX_WAITING and st["paused"] and "wait for your approval" in st["paused"], str(st))
p3 = office.payload(snap, [], agency={"stats": st, "ready": agency.ready()})
check("the pause shows as the stall in 2.0", p3["stall"] == st["paused"])

print("the live console — /v2")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
data = tempfile.mkdtemp(prefix="phx-v2-")
os.environ.pop("GOV_DATA_DIR", None)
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
    check("/v2 serves the work board", st == 200 and b"/pages/v2/board.js" in body and b"three.webgpu.js" not in body)
    check("the board's menu is five places, with the 3D views under More",
          all(x in body for x in (b'href="#work"', b'href="#team"', b'href="#clients"', b'href="#apps"', b"<summary>More</summary>",
                                  b'href="/v2?view=atrium"', b'href="/v2?view=office"')))
    st, h, body = get("/v2?view=atrium")
    check("/v2?view=atrium serves the 3D page", st == 200 and b"three.webgpu.js" in body)
    check("the 3D page has a title and a way back to the board",
          "<title>Phoenix 2.0</title>".encode() in body and b"/pages/v2/main.js" in body and b'href="/v2"' in body)
    st, h, body = get("/v2?view=office")
    check("/v2?view=office serves the 3D page", st == 200 and b"three.webgpu.js" in body)
    st, h, body = get("/pages/v2/board.js")
    check("the board reads the same feed and the same gate as the 3D views",
          st == 200 and b"/api/v2/office" in body and b"/api/v2/brief" in body and b"X-Console-Token" in body)
    check("the board groups work as Needs you, In progress and Done",
          all(x in body for x in (b"'Needs you'", b"'In progress'", b"'Done'")))
    st, h, body = get("/pages/v2/board.css")
    check("board stylesheet", st == 200 and h.get("Content-Type", "").startswith("text/css"))
    st, h, body = get("/api/v2/office")
    d = json.loads(body)
    want = {"turn", "vision", "world", "spend", "agents", "board", "gate", "feed", "decisions", "memory",
            "careers", "tiers", "workshop", "language"}
    check("/api/v2/office has every section", want <= set(d), str(want - set(d)))
    check("agents are at work", len(d["agents"]) > 0)
    check("the settlement is paused by default in 2.0", d["settlement"] and d["settlement"]["paused"] is True
          and not any(office.settlement_noise(i["body"]) for i in d["feed"]), str(d.get("settlement")))
    check("the feed has real messages", len(d["feed"]) > 0 and all("kind" in i for i in d["feed"]))
    check("payload stays small", len(body) < 200_000, str(len(body)))
    st, h, body = get("/pages/vendor/three-r188/three.core.js", {"Accept-Encoding": "gzip"})
    check("engine is gzipped", h.get("Content-Encoding") == "gzip" and b"REVISION = '188'" in gzip.decompress(body))
    st, h, body = get("/pages/vendor/three-r188/three.core.js")
    check("engine without gzip still works", "Content-Encoding" not in h and b"REVISION = '188'" in body)
    for f_ in ("three.webgpu.js", "three.nodes.js", "three.tsl.js", "addons/controls/OrbitControls.js"):
        st, h, body = get("/pages/vendor/three-r188/" + f_)
        check(f"vendored {f_}", st == 200 and len(body) > 1000)
    for f_ in ("main.js", "ui.js", "office.js", "atrium.js"):
        st, h, body = get("/pages/v2/" + f_)
        check(f"view module {f_}", st == 200 and len(body) > 100)
    st, h, body = get("/pages/v2/ui.js")
    check("no 3D: WebGL 2 is retried, then a live 2D office is drawn with the reason and how to fix it",
          b"forceWebGL: true" in body and b"function render2d" in body and b"graphics acceleration" in body
          and b"console.error" in body)
    st, h, body = get("/pages/v2/office.css")
    check("stylesheet", st == 200 and h.get("Content-Type", "").startswith("text/css"))
    st, h, body = get("/")
    check("the classic console is untouched at /", st == 200)
finally:
    proc.terminate()
    proc.wait(10)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
