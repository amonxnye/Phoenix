"""Phoenix 2.0 — the office view (/v2).

One small payload for the 3D office: who sits where, what each agent is doing,
what the board last decided, what waits at the human gate, and a feed of the
real messages the organization sent. Nothing here is scripted: every line of the
feed is a row the engine already wrote to the permanent message log.

Pure functions, so verify_v2.py can test them without a running world.
"""
from __future__ import annotations

import re

BOARD = ("Prudence", "Growth", "Ledger")
ARROW = " → "


def feed_item(thread: str, m: dict, followed: dict) -> dict:
    """Turn one message-log row into a feed item: who spoke, to whom, what kind."""
    sender, body, ts = m.get("sender", ""), m.get("body", ""), m.get("ts", 0.0)
    to, kind = "", "note"
    if thread == "chief":                          # the Chief Governor and the human
        if sender == "operator":
            sender, to, kind = "you", "chief", "human"
        else:
            sender, to, kind = "chief", "you", "gate"
    elif thread == "all":
        sender, to, kind = ("you" if sender == "operator" else sender), "all", "broadcast"
    elif ARROW in sender:                          # an addressed agent-to-agent message
        sender, to = sender.split(ARROW, 1)
        kind = "talk"
    elif sender == "Board vote":
        sender, to, kind = "board", "", "vote"
    elif sender in BOARD:
        kind = "board"
    elif sender == "Chief Governor":
        sender, to, kind = "chief", "all", "directive"
    item = {"ts": ts, "from": sender, "to": to, "kind": kind, "body": body}
    for k in ("wire", "lang", "enc", "tok_plain", "tok_wire"):   # the agents' own language (gov/lingo.py)
        if m.get(k):
            item[k] = m[k]
    if m.get("why") and m.get("wire"):
        item["lang_why"] = m["why"]                # why the sender chose that form
    if kind == "talk":
        item["heard"] = followed.get((sender, to, round(ts, 3)), False)
    return item


def feed(internal: list, chief: list, broadcast: list, recent: list) -> list:
    """Every thread the office shows, merged oldest first."""
    followed = {(r["from"], r["to"], round(r["ts"], 3)): bool(r.get("followed")) for r in recent}
    items = ([feed_item("internal", m, followed) for m in internal]
             + [feed_item("chief", m, followed) for m in chief]
             + [feed_item("all", m, followed) for m in broadcast])
    return sorted(items, key=lambda i: i["ts"])


def careers_by_agent(careers: list, live: set, per_agent: int = 25) -> dict:
    """Each live agent's recent life story (born, retask, message, promote, gate…)."""
    out = {}
    for c in careers:
        if c["uid"] in live and c["uid"] not in out:   # careers() lists the newest generation first
            out[c["uid"]] = [{"turn": e["turn"], "event": e["event"], "detail": (e["detail"] or "")[:200],
                              "ts": e.get("ts")} for e in c["events"][-per_agent:]]
    return out


def payload(snap: dict, items: list, decisions: list | None = None, lessons: list | None = None,
            lessons_count: int = 0, careers: list | None = None, tiers: list | None = None,
            workshop: list | None = None, language: dict | None = None,
            jobs: list | None = None, agency: dict | None = None) -> dict:
    """The office payload, cut down from the full /api/state snapshot.

    decisions = anchor.reasons_top (what was decided, why, from which inputs);
    lessons = anchor.skills_top (the shared memory); careers = anchor.careers;
    workshop = apps the agents build in their sandbox (gov/studio.py, empty until it lands);
    language = lingo.summary(), the agents' own lexicon (None until gov/lingo.py lands);
    jobs = agency.briefs() (or workspace.tasks() before the agency runs): the client jobs;
    agency = {"stats": agency.stats(), "ready": agency.ready()} when the agency world runs.
    Then the goal is the agency's, its drafts wait at the gate, and the old settlement's
    chatter (gathering food, wood, gold; ages) is left out of this view."""
    units = {u["unit_id"]: u for u in snap.get("units", [])}
    gate = [{"unit_id": uid, "action": u["pending"].get("action", "")}
            for uid, u in units.items()
            if u.get("pending") and u["pending"].get("reversible") is False]
    agents = [{k: a.get(k) for k in ("uid", "role", "tier", "task", "status", "tokens", "budget",
                                     "contribution", "health", "overwork", "pending")}
              for a in snap.get("agents", [])]
    v = snap.get("vision", {})
    sysd = snap.get("system", {})
    settlement = None
    if agency:
        st = agency["stats"]
        settlement = {"vision": v.get("name", ""), "gate": len(gate), "paused": bool(agency.get("settlement_paused"))}
        v = {"name": st["goal"], "progress": st["progress"]}
        gate = list(agency["ready"])
        items = [i for i in items if not settlement_noise(i.get("body", ""))]
        decisions = [d for d in (decisions or []) if not settlement_noise(d.get("decision", "") + " " + d.get("why", ""))]
    return {
        "turn": snap.get("turn", 0),
        "brain": snap.get("brain", ""),
        "vision": {"name": v.get("name", ""), "progress": v.get("progress", 0),
                   "goal_met": bool(snap.get("goal_met")) and not agency},
        "settlement": settlement,
        "world": {k: snap.get("world", {}).get(k) for k in ("food", "wood", "gold", "age")},
        "spend": {"spent": snap.get("spent", 0), "cap": snap.get("cap", 0)},
        "agents": agents,
        "retired": sum(1 for r in snap.get("roster", []) if not r.get("alive")),
        "board": {"seats": list(BOARD), "last": (snap.get("board") or {}).get("last")},
        "gate": gate,
        "proposals": {"development": bool(snap.get("dev_proposal")),
                      "cap": bool(snap.get("cap_proposal"))},
        "stall": sysd.get("stall") or ((agency or {}).get("stats") or {}).get("paused"),
        "feed": items[-80:],
        "decisions": [{k: d.get(k) for k in ("id", "turn", "actor", "decision", "why", "derived_from",
                                             "authorized_by", "outcome", "ts")}
                      for d in (decisions or [])],
        "memory": {"lessons": lessons or [], "count": lessons_count,
                   "facts": (snap.get("knowledge") or {}).get("facts", 0)},
        "careers": careers_by_agent(careers or [], {a["uid"] for a in agents}),
        "tiers": [{"name": t["name"], "promote_at": t["promote_at"]} for t in (tiers or [])],
        "workshop": (workshop or [])[:12],
        "language": language,
        "jobs": job_board(jobs or []),
    }


_NOISE = re.compile(r"\b(food|wood|gold|gather\w*|herald|Stone Age|Tool Age|Bronze Age|Castle Age|"
                    r"Iron Age|age-up|lumber|mill|mining|wheelbarrow|granary|settlement)\b", re.I)


def settlement_noise(text: str) -> bool:
    """True for a line about the old settlement world (resources, ages, gathering)."""
    return bool(_NOISE.search(text or ""))


JOB_STATUS = {"open": "open", "assigned": "in progress", "done": "accepted"}   # workspace tasks


def job_board(tasks: list) -> dict:
    """Client jobs for the service view. A job is accepted only when its test passes."""
    items = [t if "title" in t and "agent" in t else
             {"id": t["id"], "title": t.get("title") or t.get("test", ""),
              "status": JOB_STATUS.get(t.get("status"), t.get("status", "")),
              "agent": t.get("solved_by") or t.get("assigned_to") or ""} for t in tasks]
    done = sum(1 for i in items if i["status"] == "accepted")
    return {"items": items[-30:], "accepted": done, "total": len(items),
            "open": sum(1 for i in items if i["status"] == "open")}
