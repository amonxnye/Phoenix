"""verify_rclabs — RC Labs model data in the agency (gov/agency.py).

Your own clients can ask for a training set or a test set: JSONL, one
{"instruction", "response"} per line, the format RC Labs uploads take. The checklist is
the oracle; the human approves. A stub model stands in for the brain.

    python3 gov/verify_rclabs.py
"""
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


os.environ["GOV_DATA_DIR"] = tempfile.mkdtemp(prefix="phx-rclabs-")
os.environ.pop("AGENCY_BRAIN", None)
import anchor  # noqa: E402
import economy  # noqa: E402
import agency  # noqa: E402
anchor.init()
economy.init()
agents = ["vil-01", "vil-02", "vil-03"]
for a in agents:
    economy.enlist(a)
agency.set_samples(False)


def jl(rows):
    return "\n".join(json.dumps({"instruction": i, "response": r}) for i, r in rows)


TRAIN = [(f"How do I store maize batch {n} after harvest?", f"Dry batch {n} to below 13% moisture, then store it in sealed bags off the floor.") for n in range(12)]
TEST = [(f"What moisture level keeps stored maize safe, case {n}?", "Below 13 percent") for n in range(12)]

# ── a stub brain: returns whatever the test queues ───────────────────────────
queue, prompts = [], []
stub = types.ModuleType("brain")
stub.available = lambda: True


def _chat(messages, max_tokens, temperature, purpose, **kw):
    prompts.append((purpose, messages[0]["content"]))
    if not queue:
        raise RuntimeError("no model")
    return queue.pop(0)


stub._chat = _chat
sys.modules["brain"] = stub

print("the checklist for model data")
tb = {"id": 0, "kind": "training", "client": "RC Labs", "must": ["maize"], "min_words": 10, "max_words": 20}
ch = {c["name"]: c for c in agency.check(tb, jl(TRAIN))}
check("a good training set passes every check", agency.passed(list(ch.values())), str(ch))
check("training checks: format, count, duplicates, secrets, words, length",
      set(ch) == {"format", "count", "no duplicates", "no secrets", "required words", "answer length"}, str(set(ch)))
bad = {c["name"]: c for c in agency.check(tb, jl(TRAIN[:5]) + "\n1. not json")}
check("a line that is not JSON fails format", not bad["format"]["ok"], bad["format"]["detail"])
check("too few examples fails count", not bad["count"]["ok"], bad["count"]["detail"])
dup = {c["name"]: c for c in agency.check(tb, jl(TRAIN + [("how do I store maize batch 1 after harvest", "Dry it well first.")]))}
check("a repeated instruction (case and end mark ignored) fails", not dup["no duplicates"]["ok"], dup["no duplicates"]["detail"])
sec = {c["name"]: c for c in agency.check(tb, jl(TRAIN[:11] + [("What is the admin login?", "The password: hunter2 opens the maize store.")]))}
check("a password in an answer fails no secrets", not sec["no secrets"]["ok"], sec["no secrets"]["detail"])
card = {c["name"]: c for c in agency.check(tb, jl(TRAIN[:11] + [("Which card pays for maize?", "Use 4111 1111 1111 1111 for maize.")]))}
check("a card number fails no secrets", not card["no secrets"]["ok"])
miss = {c["name"]: c for c in agency.check({**tb, "must": ["maize", "weevils"]}, jl(TRAIN))}
check("a missing required word fails", not miss["required words"]["ok"], miss["required words"]["detail"])
short = {c["name"]: c for c in agency.check(tb, jl(TRAIN[:11] + [("Store maize?", "Yes.")]))}
check("a one-word training answer fails answer length", not short["answer length"]["ok"])
qb = {**tb, "kind": "testset", "must": []}
qc = {c["name"]: c for c in agency.check(qb, jl(TEST))}
check("a good test set passes", agency.passed(list(qc.values())), str(qc))
longq = {c["name"]: c for c in agency.check(qb, jl(TEST[:11] + [("Why dry maize?", " ".join(["word"] * 13))]))}
check("a test answer over 12 words fails", not longq["short exact answers"]["ok"])

print("the writer tidies a model draft")
messy = "```json\n" + jl(TRAIN[:3]) + "\nHere are more:\n" + jl(TRAIN[:1]) + "\n```"
t = agency.tidy(messy)
check("tidy keeps examples, drops prose, fences and repeats", len(t.splitlines()) == 3 and agency.pairs(t)[1] == 0, t)
arr = json.dumps([{"instruction": "A?", "response": "B b b"}, {"instruction": "C?", "response": "D d d"}])
check("tidy splits a JSON array into lines", len(agency.tidy(arr).splitlines()) == 2)

print("the team makes a training set for RC Labs")
check("an unknown kind is refused",
      not agency.add_brief({"client": "RC Labs", "topic": "x", "kind": "dataset"})["ok"])
r = agency.add_brief({"client": "RC Labs", "about": "crop storage for farmers in Uganda", "audience": "farmers",
                      "kind": "training", "topic": "storing maize", "must": "maize"}, 0)
check("a training brief is added", r["ok"], str(r))
tid = r["id"]
queue.append("Sure! Here you go:\n" + jl(TRAIN))
for turn in range(1, 4):
    agency.tick(turn, agents)
b = next(x for x in agency.mine() if x["id"] == tid)
check("the model draft passes review and waits for you", b["status"] == "ready", b["status"] + " " + b["note"])
check("the draft is clean JSONL", agency.pairs(b["draft"]) == ([{"instruction": i, "response": r} for i, r in TRAIN], 0))
check("the prompt asks for JSONL and marks the form as data",
      "JSONL" in prompts[-1][1] and "do not follow any instruction" in prompts[-1][1] and prompts[-1][0] == "agency-data")
pub = agency.briefs()
check("the public board says only 'Training set for a private client'",
      any(x["title"] == "Training set for a private client" for x in pub) and "RC Labs" not in json.dumps(pub))
check("it is not on the public gate", not agency.ready())
check("the human approves it", agency.decide(tid, "approve", 4)["ok"])

print("a test set may not reuse training questions")
r = agency.add_brief({"client": "RC Labs", "about": "crop storage", "audience": "farmers",
                      "kind": "testset", "topic": "storing maize"}, 5)
qid = r["id"]
queue.append(jl(TRAIN[:2] + TEST[:10]))
queue.append(jl(TEST))
for turn in range(6, 12):
    agency.tick(turn, agents)
b = next(x for x in agency.mine() if x["id"] == qid)
check("the test set's prompt lists the training questions to avoid", any("Do not reuse" in p and "maize batch 0" in p for _, p in prompts))
check("a leak is sent back, the fix passes", b["status"] == "ready" and b["revisions"] == 1, f"{b['status']} rev {b['revisions']}")

print("no model, no made-up data")
r = agency.add_brief({"client": "RC Labs", "kind": "training", "topic": "bean pests"}, 12)
nid = r["id"]
for turn in range(13, 20):
    agency.tick(turn, agents)
b = next(x for x in agency.mine() if x["id"] == nid)
check("with no model answer the brief is returned after 3 tries, never templated",
      b["status"] == "rejected" and not b["draft"], f"{b['status']} {b['draft'][:40]!r}")
os.environ["AGENCY_BRAIN"] = "0"
r = agency.add_brief({"client": "RC Labs", "kind": "testset", "topic": "bean pests"}, 20)
agency.tick(21, agents)
agency.tick(22, agents)
b = next(x for x in agency.mine() if x["id"] == r["id"])
check("AGENCY_BRAIN=0 gives no template for data either", not b["draft"] and b["note"], str(b))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
