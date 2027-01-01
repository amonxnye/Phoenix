"""Live RTS operator console for the Age of Empires MVP.

The director auto-plays in the background — villagers gather, get re-tasked, the
settlement develops, the anchor learns — and the whole organization drives toward the
Vision. The one thing it will NOT do on its own is the irreversible Age-up: that spawns
a herald which parks at the gate and waits for YOU to approve in the command queue.
Autonomy, inside the gate.

Panels: Vision progress · World · Fleet · Command queue · Development tree · Event log ·
Knowledge. All live from the checkpointer + World + anchor. Standard library only.

Run:  python3 gov/sim_console.py --seed   # then open http://127.0.0.1:8788
"""

import json
import os
import random
import re
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anchor
import board
import brain
import director as D
import economy
import lives
import governor as G
import office
import sim
import vision as V

# Performance tuning (from live behaviour review):
# - cap 1M: a mature fleet of foremen/delegates carries real lifetime budgets; the
#   old 500k jammed spawning permanently once agents matured.
# - TICK 3s: the 2s pace saturated the process with model calls.
# - idle threshold 2×TICK: "idle" now means genuinely stale, not "since last tick".
G.TOKEN_CAP = 1_000_000
TICK = float(os.environ.get("WORLD_TICK", "3"))
# The most model time one director turn may spend, retries included — always well
# inside the watchdog's patience (max(20 × TICK, 300) s), so a slow model can make a
# turn duller but can never make the world restart.
# Phoenix 2.0 (Amonte, 2027-01-01: "switch it off in 2.0"): while the content agency
# runs, the old food/wood/gold settlement is paused. Agents are still staffed by the
# Board and still talk, but nobody gathers, builds or trades. SETTLEMENT=1 brings it back.
SETTLEMENT = os.environ.get("SETTLEMENT", "0" if os.environ.get("AGENCY", "1") != "0" else "1") != "0"
DRIVER_MODEL_BUDGET_S = min(float(os.environ.get("DRIVER_MODEL_BUDGET_S", "180")), max(20 * TICK, 300) - 60)
MODEL_TEST_GAP_S = 10            # the models page's Test button: at most one real call per 10s
# Article IV.7 — tacit consent: a decision queued for the human this long goes back
# to the Board for a final vote; quorum yes proceeds AS IF approved, loudly logged.
TACIT_CONSENT_S = int(os.environ.get("TACIT_CONSENT_S", "3600"))
G.IDLE_AFTER_S = 2 * TICK
TARGET_VILLAGERS = 4

# ── The substrate, watched from outside itself ───────────────────────────────
#
# Four outages traced to one shape: a write failing where nothing could report it,
# because every reporting channel was itself a write to the thing that had failed.
# These two live in memory and speak on stderr, so they still work when the volume
# does not. A world that cannot write is a world that cannot govern; it must say so.

_STORAGE = {"faults": 0, "last": "", "ts": 0.0}


def _storage_fault(where: str) -> None:
    """Record a failed write somewhere the failure cannot suppress: process memory
    and stderr. Throttled, because the failing case repeats every tick."""
    _STORAGE["faults"] += 1
    _STORAGE["last"] = where
    _STORAGE["ts"] = time.time()
    n = _STORAGE["faults"]
    if n <= 3 or n % 200 == 0:
        print(f"[storage] write FAILED at {where} — {n} total; the anchor is "
              f"unwritable and the world cannot record anything",
              file=sys.stderr, flush=True)


def _restart_helps() -> bool:
    """Would restarting actually fix this? Two ways the answer is no.

    The substrate is the fault — a full or unwritable volume survives a restart
    untouched, so exiting just destroys the console that would have explained it.
    Or we have already tried: three restarts in an hour is a loop, not a recovery,
    and a platform reads a looping process as a failed deployment.
    """
    if _STORAGE["faults"] or _disk()["used_pct"] >= 99:
        return False
    try:                                  # the budget only needs the anchor in the
        now = time.time()                 # branch where the anchor still works
        raw = anchor.config_get("wd_restarts", "")
        n, first = (int(x) for x in raw.split(":")) if ":" in raw else (0, int(now))
        if now - first > 3600:
            n, first = 0, int(now)        # a fresh hour, a fresh budget
        if n >= 3:
            return False
        anchor.config_set("wd_restarts", f"{n + 1}:{first}")
    except Exception:
        pass                              # can't read the budget — don't block recovery
    return True


def _disk() -> dict:
    """Free space on the data volume. The data diet slowed the fill; it never gave
    us a gauge, so the tank ran dry unannounced."""
    try:
        st = os.statvfs(os.path.dirname(anchor.EVENTS_PATH) or ".")
        total = st.f_blocks * st.f_frsize
        free = st.f_bavail * st.f_frsize
        return {"total_mb": round(total / 1e6, 1), "free_mb": round(free / 1e6, 1),
                "used_pct": round(100 * (total - free) / max(1, total), 1)}
    except OSError:
        return {"total_mb": 0.0, "free_mb": 0.0, "used_pct": 0.0}


_LOCK = threading.Lock()
_FRESH_WORLD = not os.path.exists(sim.DB)
_CP = sim.connect()
_GRAPH = sim.build(_CP)
anchor.init()
economy.init()

_S = {"turn": 0, "villagers": [], "heralds": 0, "side_effects": 0, "seq": 0,
      "goal_met": False, "last_vote": None, "vision_key": V.DEFAULT_VISION,
      "orders": {}, "notified": set(), "dev_proposal": None,
      "born": {}, "last_turn_ts": time.time()}


# Decisions that wait on the human outlive a restart (a deploy, often one the improvement
# cycle caused). Kept in the anchor config, restored at boot: the pending development
# proposal, the age-up gate's IV.7 clock, and a met vision with its IV.7 clock.
def _set_dev_proposal(prop: dict | None) -> None:
    _S["dev_proposal"] = prop
    anchor.config_set("dev_proposal", json.dumps(prop, default=str) if prop else "")


def _set_gate_clock(ts: float | None) -> None:
    if ts:
        _S["gate_since_ts"] = ts
    else:
        _S.pop("gate_since", None)
        _S.pop("gate_since_ts", None)
    anchor.config_set("gate_since_ts", repr(ts) if ts else "")


def _set_goal_met(met: bool, ts: float | None = None) -> None:
    _S["goal_met"] = met
    if met and ts:
        _S["goal_met_ts"] = ts
    else:
        _S.pop("goal_met_ts", None)
    anchor.config_set("goal_met", "1" if met else "")
    anchor.config_set("goal_met_ts", repr(ts) if met and ts else "")


def _config_float(key: str) -> float:
    try:
        return float(anchor.config_get(key) or 0)
    except ValueError:
        return 0.0
# ── Article II: renewal. Defined BEFORE the boot block below, which calls it: on a restart an
# enlisted agent whose thread ended or went missing is renewed at import time. It used to be
# defined ~250 lines later, so that restart died with NameError and crash-looped.
def _forget_thread(uid: str) -> None:
    """Drop a DEAD thread's checkpoint history. The permanent record of the agent —
    career, lineage, telemetry — lives in the anchor; the checkpointer history of the
    dead serves nothing and grew without bound (888 lifetime agents = a fat game DB
    and the memory climb Railway's charts showed). Best-effort: skipped silently on
    checkpointers without delete support."""
    try:
        if hasattr(_CP, "delete_thread"):
            _CP.delete_thread(uid)
    except Exception:
        pass


def _renew(uid: str, u, why: str, event: str = "renewed") -> int | None:
    """Article II as amended: an agent is never struck off by the system. Its season is
    closed (the old thread stood down and forgotten, its compute added to the lifetime
    burn) and it returns at once on the SAME identity — the ledger keeps its rank and
    contribution, the anchor keeps its career. Returns the event id."""
    try:
        if u is not None and u.pending:
            sim.resume(_GRAPH, uid, "dismiss")
    except Exception:                              # noqa: BLE001 — a thread that cannot close still renews
        pass
    if u is not None:
        anchor.counter_add("lifetime_spend", u.tokens)
    _forget_thread(uid)
    res = (_S.get("orders") or {}).get(uid) or (_S.get("last_res") or {}).get(uid) \
        or lives.temperament(uid)["favourite"]
    try:
        sim.spawn(_GRAPH, uid, "villager", resource=res)
    except Exception as e:                         # noqa: BLE001 — recorded, the agent stays enlisted
        anchor.record(_S["turn"], "error", f"{uid} could not be renewed: {type(e).__name__}: {str(e)[:120]}")
    economy.enlist(uid)                            # no-op for the living: rank and contribution kept
    if uid not in _S["villagers"]:
        _S["villagers"].append(uid)
    _S["born"][uid] = _S["turn"]                   # the season's start, for burn math
    ev = anchor.record(_S["turn"], "renew", f"{uid} {event} — {why}; same career, same rank")
    anchor.career_add(uid, _S["turn"], event, why)
    return ev


START_TS = time.time()
if _FRESH_WORLD:
    # A new world, same memory: the generation counter rises so agent ids stay unique
    # in the permanent career records across world resets.
    gen = anchor.new_generation()
    anchor.config_set("turn", "0")
    anchor.config_set("seq", "0")
    anchor.config_set("heralds", "0")
    anchor.config_set("vision_key", V.DEFAULT_VISION)
    _set_dev_proposal(None)
    _set_gate_clock(None)
    _set_goal_met(False)
    anchor.record(0, "generation", f"world generation {gen} begins — memory carried forward")
else:
    # A RESTART (deploy, crash) is not a new world: restore the counters and re-adopt
    # the living fleet, or agent ids collide, the turn clock jumps backwards in the
    # permanent log, and working agents are abandoned as unreapable zombies.
    _S["turn"] = anchor.counter_get("turn")
    _S["seq"] = anchor.counter_get("seq")
    _S["heralds"] = anchor.counter_get("heralds")
    _vk = anchor.config_get("vision_key", "")
    if _vk in V.VISIONS:
        _S["vision_key"] = _vk                    # the human's adopted vision persists
    if _S["seq"] == 0:      # first boot on persisted counters: seed from history
        _nums = [int(r["agent"].split("-")[1]) for r in economy.roster(alive_only=False)
                 if r["agent"].startswith("vil-") and r["agent"].split("-")[1].isdigit()]
        _S["seq"] = max(_nums, default=0)
        anchor.config_set("seq", str(_S["seq"]))
    # (the herald counter is persisted; no full-scan recovery — a scan of all history
    # at boot is exactly the stall we're avoiding)
    anchor.CURRENT_TURN = _S["turn"]
    # Re-adopt only agents whose threads can still WORK. A `done` thread can never be
    # resumed — re-adopting it seats a zombie that blocks staffing and never gathers
    # (the run-3 collapse). Read ONLY the roster's candidates — a full checkpointer
    # scan at boot walks every thread ever and stalls startup as history grows.
    _cand = [r["agent"] for r in economy.roster() if r["agent"].startswith("vil-")]
    _cand += [f"herald-{i:02d}" for i in range(max(1, _S["heralds"] - 2), _S["heralds"] + 1)]
    _threads = {u.unit_id: u for u in G.units(_GRAPH, _CP, only=_cand)}
    for _u in _threads.values():                  # an inherited gate keeps its IV.7 clock
        if _u.pending and _u.pending.get("reversible") is False:
            _S["gate_since"] = _S["turn"]
            _set_gate_clock(_config_float("gate_since_ts") or time.time())
    try:                                          # a development proposal awaiting the human
        _dp = json.loads(anchor.config_get("dev_proposal") or "null")
    except ValueError:
        _dp = None
    _S["dev_proposal"] = _dp if isinstance(_dp, dict) else None
    if anchor.config_get("goal_met"):             # a met vision is not met "again" by a restart
        _S["goal_met"] = True
        if _config_float("goal_met_ts"):
            _S["goal_met_ts"] = _config_float("goal_met_ts")
    _S["villagers"] = []
    for _r in economy.roster():
        if not _r["agent"].startswith("vil-"):
            continue
        _u = _threads.get(_r["agent"])
        if _u and _u.status != "done":
            _S["villagers"].append(_r["agent"])
        else:
            # Article II as amended: agents live on. A thread that ended is not a death;
            # the agent is renewed on the same identity, career and rank.
            _renew(_r["agent"], _u, f"its working thread had "
                                    f"{'ended' if _u else 'gone missing'} across the restart",
                   event="revived")
    import ideas as _ideas_mod                    # an idea is "voting" only while its proposal waits
    _ideas_mod.release_voting(keep=(_S["dev_proposal"] or {}).get("idea_id"))
    if anchor.counter_get("token_cap"):           # board rewards / operator cap edits persist
        G.TOKEN_CAP = anchor.counter_get("token_cap")
    for _c in anchor.careers(200):                # rebuild birth turns for burn math
        if _c["gen"] == anchor.generation() and _c["uid"] in _S["villagers"]:
            for _e in _c["events"]:
                if _e["event"] == "born":
                    _S["born"][_c["uid"]] = _e["turn"]


def _next_dev_need() -> tuple[str, str] | None:
    """What "more developments" means in gathering terms: the resource the cheapest
    unbuilt development is short of. Without this, "build more" is an instruction the
    fleet has no way to act on, so it falls back to gathering whatever is easiest."""
    unbuilt = [d for d in sim.dev_catalog() if not d["built"] and d.get("cost")]
    if not unbuilt:
        return None
    d = min(unbuilt, key=lambda x: sum(x["cost"].values()))
    res = max(d["cost"], key=lambda k: d["cost"][k])
    return res, f"{d['name']} needs {d['cost']}"


def _diverse_pick(w: dict) -> tuple[str, str]:
    """No gradient to follow — so spread, instead of converging.

    Adapted from the quality-diversity idea in autonomous-search systems, and aimed
    at a failure we actually suffered: a greedy rule with nothing left to optimise
    becomes a monoculture. "Bank the best learned yield" is self-reinforcing — the
    resource gathered most gets the camps and the observations, so it stays "best"
    forever. The live fleet spent 12,218 turns and 65.7% of all its activity on one
    resource it already held at 14,932x the target.

    The rule is only applied where it belongs. When a component of the Vision is
    short there IS a gradient, and converging on it is correct; diversity is for the
    case where nothing is short, which is exactly where the monoculture formed.
    """
    recent = _S.get("recent_gathers", [])
    counts = {r: recent.count(r) for r in sim.RESOURCES}
    pick = min(sim.RESOURCES, key=lambda r: (counts[r], w[r]))
    return pick, (f"nothing is short, so spread rather than bank: {pick} has had "
                  f"{counts[pick]} of the last {len(recent)} assignments")


def _note_gather(res: str) -> None:
    """Remember what was assigned. The diversity rule needs a memory of its own
    choices, or it cannot tell a spread from a rut."""
    hist = _S.setdefault("recent_gathers", [])
    hist.append(res)
    del hist[:-30]


def _choose_gather(w: dict, sc: dict | None = None) -> tuple[str, str]:
    """Pick a resource AND say why — the reasoning is first-class, not implicit."""
    cost = sim.advance_cost(w["age"])
    if w["wood"] < 150:
        return "wood", f"wood at {w['wood']}, below the 150 floor needed to keep building"
    # Only fund an age-up the Vision actually wants. This branch read the NEXT age's
    # cost unconditionally, so a world that had already reached its target age kept
    # manufacturing a shortfall for an advance nobody asked for — the same defect as
    # banking surplus, one component over.
    # Every resource the leap costs counts, and the shortfall is measured as a SHARE
    # of its price: this branch predated wood in the leap and compared raw amounts,
    # so it sent the fleet to food (the largest price) while wood, the scarcest, fell.
    sc = sc or V.scorecard(w, sim.structures(), _S["side_effects"], _vision())
    fill = {r: w.get(r, 0) / v for r, v in cost.items() if v}
    if fill and min(fill.values()) < 1 and sc["age_pct"] < 100:
        r = min(fill, key=fill.get)
        return r, ("Age-up shortfall drives it: " + ", ".join(
            f"{k} {min(100, round(100 * f))}%" for k, f in fill.items()) + f" of the leap — {r} is furthest behind")
    # Rebalance guard: "bank the best yield" is a feedback loop (the resource gathered
    # most gets the camps and the observations, so it stays "best" forever and wood/gold
    # starve). When the economy is lopsided, gather the poorest stock instead.
    lo = min(sim.RESOURCES, key=lambda k: w[k])
    hi = max(sim.RESOURCES, key=lambda k: w[k])
    if w[hi] > 4 * max(1, w[lo]):
        return lo, (f"economy is lopsided — {hi} {w[hi]:,} vs {lo} {w[lo]:,}; "
                    f"rebalance into {lo} instead of banking more surplus")
    # Article I.2: a component already at 100% cannot be improved, so work that only
    # feeds it is waste. Before banking more surplus, ask what the Vision is short of.
    sc = sc or V.scorecard(w, sim.structures(), _S["side_effects"], _vision())
    if sc["econ_pct"] >= 100:
        if sc["dev_pct"] < 100:
            need = _next_dev_need()
            if need:
                res, detail = need
                return res, (f"the economy is full at {sc['extra_value_pct']:,.0f}% surplus "
                             f"and cannot move the score; developments are short at "
                             f"{sc['dev_pct']}% — gathering {res} for {detail}")
        # Nothing to converge on: spread rather than deepen the monoculture.
        return _diverse_pick(w)
    br = anchor.best_known_yield()
    if br:
        return br, f"no shortages — {br} has the best learned yield, so bank the surplus there"
    r = min(sim.RESOURCES, key=lambda k: w[k])
    return r, f"stockpile is lowest in {r}"


def _choose_build(w: dict, n_agents: int) -> tuple[str | None, str | None]:
    """Pick a development AND say why."""
    if n_agents >= w["pop_cap"] and w["wood"] >= sim.STRUCTURES["house"]["cost"]["wood"]:
        return "house", f"population {n_agents}/{w['pop_cap']} is capped — housing unlocks growth"
    for kind in ("lumber_camp", "mill", "mining_camp"):
        if w[kind] == 0 and w["wood"] >= sim.STRUCTURES[kind]["cost"]["wood"]:
            return kind, f"first {kind} raises its resource yield by 50% — compounding return"
    if not w["wheelbarrow"] and w["food"] >= 100 and w["wood"] >= 100:
        return "wheelbarrow", "affordable tech that lifts ALL yields by 25%"
    return None, None

# Template proposals used when no model is configured — the Governor still proposes.
_DEV_TEMPLATES = [
    {"name": "granary", "cost": {"wood": 150}, "kind": "yield_pct", "value": 15,
     "resource": "food", "rank": 2, "why": "store food better, waste less"},
    {"name": "sawmill", "cost": {"wood": 120, "gold": 40}, "kind": "yield_pct", "value": 15,
     "resource": "wood", "rank": 2, "why": "sharper saws, faster lumber"},
    {"name": "gold_smelter", "cost": {"wood": 160, "food": 60}, "kind": "yield_pct", "value": 15,
     "resource": "gold", "rank": 3, "why": "refine ore on site"},
    {"name": "town_watch", "cost": {"food": 80, "wood": 80}, "kind": "pop_cap", "value": 2,
     "rank": 2, "why": "order lets more villagers settle"},
    {"name": "guild_charter", "cost": {"gold": 120}, "kind": "all_yield_pct", "value": 10,
     "rank": 3, "why": "organised trades lift every yield"},
]


def _ideas():
    import ideas
    return ideas


def _saving_for_leap(w: dict) -> dict | None:
    """The next leap's price while the world is saving for it — the Vision wants the next
    age and the treasury cannot pay yet. None otherwise."""
    age = sim.canonical_age(w["age"])
    if not sim.NEXT_AGE.get(age) or V.AGES.index(age) >= V.AGES.index(_vision().target_age):
        return None
    cost = sim.advance_cost(age)
    if all(w.get(r, 0) >= v for r, v in cost.items()):
        return None
    return cost


def _propose_development():
    """The Governor proposes a new development — model + ingested knowledge when alive,
    a template otherwise. The Board pre-votes; only the human adopts."""
    # One adopted-but-unbuilt development at a time: proposing more while one waits for
    # the treasury only queues spending against the leap (and model time for nothing).
    waiting = [d["name"] for d in sim.custom_devs() if d["built"] == 0]
    if waiting:
        if f"queue:{waiting[0]}" not in _S["notified"]:
            _S["notified"].add(f"queue:{waiting[0]}")
            anchor.record(_S["turn"], "governor", f"no new development proposed while '{waiting[0]}' "
                                                  "is adopted and not yet built")
        return
    existing = [d["name"] for d in sim.dev_catalog()]
    # Article XI (world): a development already sourced from outside, cited, verified and
    # researched by the hourly cycle goes to the Board first — before anything invented.
    import ideas
    prop = ideas.take()
    if prop and prop.get("name") in existing:
        ideas.mark(prop["idea_id"], "duplicate", "a development of that name already exists")
        prop = None
    # Article XII: every other proposal is a civic work the world designs from its OWN
    # ideas — its measured qualities, its lessons, what it has built — toward utopia.
    _S["proposals_n"] = _S.get("proposals_n", 0) + 1
    leader = lives.project_leader(_S["turn"])
    if not prop and (_S["proposals_n"] % 2 == 0 or leader):
        import utopia
        prop = utopia.design(_situation())
        if prop and leader:                       # a leader starts the project, and is credited
            prop["source"] += f"; project started by {leader}"
            prop["leader"] = leader
            economy.credit(leader, 100)
            anchor.career_add(leader, _S["turn"], "project",
                              f"started the project '{prop['name']}' (+{prop['value']} {prop['resource']})")
    if not prop:
        # VI.2: only VERIFIED knowledge may steer an invention
        prop = brain.propose_development(_situation(),
                                         anchor.external(8, verified_only=True), existing)
        if prop:
            prop["source"] = f"{brain.brain_name()}+knowledge"
    if not prop:
        prop = next((dict(t) for t in _DEV_TEMPLATES if t["name"] not in existing), None)
        if prop:
            prop["source"] = "template"
    if not prop or prop.get("name") in existing:
        return
    bv = board.vote(f"development: {prop['name']}", _board_ctx(True))
    prop["board"] = bv["tally"]
    prop["board_approved"] = bv["approved"]
    prop["born_ts"] = time.time()                 # IV.7: tacit consent clocks from here
    _set_dev_proposal(prop)
    _narrate_vote(bv, prop.get("why", ""))
    # lineage: the proposal derives from ingested knowledge and the current lessons
    refs = [f"external:{k['id']}" for k in anchor.external(3, verified_only=True)]
    refs += [f"skill:{s['id']}" for s in anchor.skills_top(2) if s.get("id")]
    prop["did"] = anchor.reason_add(
        _S["turn"], "governor", f"propose development '{prop['name']}'",
        f"{prop.get('why', '')} (source {prop.get('source', '')}; board {bv['tally']})",
        derived_from=refs, authorized_by=f"board:{bv['tally']}")
    anchor.record(_S["turn"], "proposal",
                  f"governor proposes development '{prop['name']}' ({prop.get('why','')[:60]}) "
                  f"— board {bv['tally']}, awaiting the human")


def _live_ids() -> list:
    """Thread ids worth reading live: the enlisted fleet plus the last few heralds.
    NEVER full-scan the checkpointer on a hot path — history only grows."""
    ids = list(_S["villagers"])
    ids += [f"herald-{i:02d}" for i in range(max(1, _S["heralds"] - 2), _S["heralds"] + 1)]
    return ids


def _new_vid() -> str:
    # monotonic id so a reaped agent's id is never reused (avoids resuming a dead
    # thread). Persisted, so a restart can't reset the counter and rebirth the dead.
    _S["seq"] += 1
    anchor.config_set("seq", str(_S["seq"]))
    return f"vil-{_S['seq']:02d}"


def _fleet_views(views=None):
    """Views of the LIVING fleet only. The cap governs the outstanding compute of
    active agents — bounded because Article II reaps them — NOT the lifetime total of
    every thread ever, which only grows and would jam the cap shut forever."""
    if views is None:
        views = list(_by_uid().values())
    live = {r["agent"] for r in economy.roster()}
    return [u for u in views if u.unit_id in live]


def _agent_health(ratio: float, efficiency: float, status: str) -> int:
    """Health is NOT just remaining budget (that's utilisation's mirror — the
    telemetry proved 42,993 identical rows). It composes budget headroom (60%),
    productivity (40%, efficiency = contribution per 1k compute, saturating at 25),
    and an activity penalty for sitting idle."""
    h = 0.6 * (100 * (1 - min(1.0, ratio))) + 0.4 * min(100.0, efficiency * 4)
    if status == "idle":
        h -= 15
    return max(0, round(h))


def _progress_delta(window: int = 25) -> int | None:
    """Vision points moved over the last `window` turns — Growth's evidence."""
    hist = _S.get("progress_hist") or []
    if len(hist) < 2:
        return None
    cur_t, cur_p = hist[-1]
    base = next((p for t, p in hist if t >= cur_t - window), hist[0][1])
    return round(cur_p - base, 3)


def _board_ctx(affordable: bool, views=None) -> dict:
    """Disjoint evidence for the three board seats (Article VIII.1 as amended)."""
    views = views if views is not None else _fleet_views()
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    return {"affordable": affordable, "within_budget": sc["within_budget"],
            "spent": G.spent(views), "cap": G.TOKEN_CAP,
            "burn_per_turn": _S.get("fleet_burn"),
            "progress_delta": _progress_delta(),
            "understaffed": len(_S["villagers"]) < _target_villagers()}


def _breaker(key: str, escalate: str) -> bool:
    """Circuit breaker (Articles III.1 / VIII.4): after 3 identical failures the
    system stops retrying, escalates ONCE naming the blocking value, and stays muted
    until that value changes (the value is part of the key, so change auto-unmutes).
    Returns True when the action is muted."""
    counts = _S.setdefault("breaker", {})
    n = counts.get(key, 0) + 1
    counts[key] = n
    if n == 3:
        anchor.record(_S["turn"], "escalation", f"blocked 3x — {escalate}")
        anchor.msg_send("chief", "Board",
                        f"ESCALATION (Article VIII.4): {escalate} "
                        "Muted until the blocking value changes.")
    return n >= 3


def _set_cap(v: int, who: str) -> bool:
    """The ONE writer for the compute cap (single-writer rule): logs the caller,
    persists, and rejects a second mutation in the same turn."""
    if _S.get("cap_set_turn") == _S["turn"] and who != "boot":
        anchor.record(_S["turn"], "cap",
                      f"cap change by {who} REJECTED — one mutation per turn")
        return False
    old, G.TOKEN_CAP = G.TOKEN_CAP, v
    _S["cap_set_turn"] = _S["turn"]
    anchor.config_set("token_cap", str(v))
    anchor.record(_S["turn"], "cap", f"{who} set cap {old:,} → {v:,}")
    return True


def _binding_constraint() -> str:
    """Name the first thing actually stopping the world — a stall must arrive with
    its own diagnosis (Article IX.2)."""
    views = _fleet_views()
    if _pending_herald():
        return "the human gate — a herald awaits your decision on the console"
    ok, reason = G.may_spawn(views)
    if not ok:
        return f"the compute cap — {reason}"
    # WHICH COMPONENT of the vision is short? A stall in a world that is working
    # flat out is almost never "nobody is producing" — it is "everyone is producing
    # the wrong thing", and saying the former sends the operator to inspect healthy
    # agents. Name the deficit, and name what cannot close it.
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    short = [(n, p) for n, p in (("developments", sc["dev_pct"]),
                                 ("the age", sc["age_pct"]),
                                 ("the economy", sc["econ_pct"])) if p < 100]
    if short:
        name, pct = min(short, key=lambda x: x[1])
        w = sim.world()
        if name == "the age" and sc.get("leap") and sc.get("leap_pct", 100) < 100:
            # the treasury is filling toward the leap: say by how much, and what is scarcest
            fill = {r: min(100, round(100 * w.get(r, 0) / v)) for r, v in sc["leap"].items()}
            scarce = min(fill, key=fill.get)
            nxt = sim.NEXT_AGE.get(sim.canonical_age(w["age"]), "the next age")
            return (f"the treasury for the {nxt} leap — " + ", ".join(f"{r} {p}%" for r, p in fill.items())
                    + f"; {scarce} is scarcest, so gathering {scarce} moves the score")
        note = ""
        if sc["econ_pct"] >= 100:
            note = (f"; the economy is already full at {sc['extra_value_pct']:,.0f}% "
                    f"surplus, so gathering cannot move the score (Article I.2)")
        lead = "the only component short" if len(short) == 1 else "the furthest behind"
        return f"{name} — {lead}, at {pct}%{note}"
    w = sim.world()
    if len(_S["villagers"]) >= min(_target_villagers(), w["pop_cap"]):
        return "a full roster that is not producing — inspect agent states on /agents"
    return "no single constraint detected — inspect /agents and the logs"


def _by_uid():
    return {u.unit_id: u for u in G.units(_GRAPH, _CP, only=_live_ids())}


def _vision():
    return V.get(_S["vision_key"])


def _target_villagers():
    # bolder visions demand more hands; consolidating relaxes the fleet. A board
    # punishment (poor governor report) throttles births by a percentage for a while.
    base = max(2, 3 + V.AGES.index(_vision().target_age))
    if _S["turn"] < anchor.counter_get("throttle_until"):
        base = max(1, int(base * float(anchor.config_get("birth_throttle", "1") or 1)))
    return base


def _adopt_vision(key: str, actor: str = "operator"):
    """A new Vision is adopted — a fresh mental update cascades to every agent.
    Article I.7: a met Vision is consumed; a vision identical to the standing one is
    rejected. Normally the human's power; IV.7 lets tacit consent exercise it."""
    if key not in V.VISIONS:
        return
    if key == _S["vision_key"]:
        anchor.record(_S["turn"], "vision-change",
                      f"REJECTED — '{V.get(key).name}' is already the standing vision (I.6); "
                      "choose a different goal")
        return
    _S["vision_key"] = key
    _S["_vision_actor"] = actor
    anchor.config_set("vision_key", key)        # the adopted vision survives restarts
    _set_goal_met(False)                        # re-open the drive toward the new goal
    for uid in _S["villagers"]:
        anchor.record(_S["turn"], "rebrief", f"{uid} re-briefed → {V.get(key).name}")
    anchor.record(_S["turn"], "vision-change",
                  f"{_S.pop('_vision_actor', 'operator')} adopted vision → {V.get(key).name}")


# ── operator controls (every action is logged so the Board & governor see it) ──

def _op_add(resource: str = "") -> tuple[bool, str]:
    """Operator adds an agent — a token-maxing power, so it goes through the Board."""
    views = _fleet_views()
    ok, reason = G.may_spawn(views)
    uid = _new_vid()
    bv = board.vote(f"operator add {uid}", _board_ctx(ok, views))
    _S["last_vote"] = bv
    if not bv["approved"]:
        _S["seq"] -= 1
        anchor.config_set("seq", str(_S["seq"]))
        anchor.record(_S["turn"], "board", f"[{bv['tally']}] BLOCKED operator add — {reason if not ok else 'no quorum'}")
        _narrate_vote(bv, reason if not ok else "no quorum")
        return False, f"board blocked ({bv['tally']})"
    res = resource if resource in sim.RESOURCES else D._scarcest(sim.world())
    sim.spawn(_GRAPH, uid, "villager", resource=res)
    economy.enlist(uid)
    _S["villagers"].append(uid)
    anchor.record(_S["turn"], "operator", f"added {uid} → gather {res} (board {bv['tally']})")
    anchor.career_add(uid, _S["turn"], "born", f"added by operator (board {bv['tally']}) → gather {res}")
    _narrate_vote(bv)
    return True, uid


def _op_terminate(uid: str) -> None:
    """Operator terminates an agent — irreversible, so the human click is the gate."""
    u = _by_uid().get(uid)
    if u and u.pending:
        sim.resume(_GRAPH, uid, "dismiss")
    economy.retire(uid)
    if uid in _S["villagers"]:
        _S["villagers"].remove(uid)
    _S["orders"].pop(uid, None)
    anchor.record(_S["turn"], "operator", f"terminated {uid} (human gate)")
    anchor.career_add(uid, _S["turn"], "terminated", "by operator at the human gate")
    if u:
        anchor.counter_add("lifetime_spend", u.tokens)
    _forget_thread(uid)


def _op_order(uid: str, resource: str) -> bool:
    """Operator sends an agent a standing order — a message that changes its work."""
    if resource not in sim.RESOURCES:
        return False
    _S["orders"][uid] = resource                       # sticky: the driver honours it
    u = _by_uid().get(uid)
    if u and u.pending and u.pending.get("reversible") is not False:
        sim.resume(_GRAPH, uid, f"gather:{resource}")
        economy.credit(uid, sim.QUOTA * sim.effective_yield(resource))
    anchor.record(_S["turn"], "message", f"operator → {uid}: standing order gather {resource}")
    anchor.career_add(uid, _S["turn"], "message", f"operator standing order: gather {resource}")
    return True


def _op_cap(new_cap) -> bool:
    """Operator updates the hard spend cap — through the single cap writer, so an
    operator click and a board reward can't fight over it in the same turn."""
    try:
        v = max(1_000, int(new_cap))
    except (TypeError, ValueError):
        return False
    return _set_cap(v, "operator")


# ── chat: agents, board and the Chief Governor talk to the human ──────────────

def _participants() -> list[dict]:
    parts = [{"key": "chief", "name": "Chief Governor", "role": "governor"}]
    parts += [{"key": g, "name": g, "role": "board"} for g in board.GOVERNORS]
    parts += [{"key": u, "name": u, "role": economy.role(u)} for u in _S["villagers"]]
    return parts


def _persona_for(key: str) -> str:
    if key == "chief":
        return "the Chief Governor"
    if key in board.GOVERNORS:
        return f"{key}, a member of the Board of Governors"
    return f"{key}, a {economy.role(key)} agent"


def _situation() -> str:
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    w = sim.world()
    base = (f"Vision '{_vision().name}' at {sc['progress']}%. Age {w['age']}, food {w['food']} "
            f"wood {w['wood']} gold {w['gold']}, {len(_S['villagers'])} agents, "
            f"side-effects {sc['side_effects']}/{sc['side_effect_budget']}.")
    # Relevance, not recency: the lessons that bear on THIS situation (BM25 over the
    # live lesson set) rather than whatever was learned most recently.
    lessons = anchor.skills_relevant(base, 3)
    if lessons:                       # wisdom flows into every decision that reads the situation
        # Per-lesson budget (III.4), not just an overall one: every model call the fleet
        # makes reads this string, so one rambling lesson would otherwise crowd the other
        # two out of the tail brain.clip keeps — and tax every call while doing it.
        base += " Lessons that apply here: " + brain.clip_join(
            "lessons", "lesson", (x["lesson"] for x in lessons), " | ")
    return base


def _digest(trigger: str) -> dict:
    """Hard numbers about the run so far — what the retrospective distills from."""
    import re as _re
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    kinds = {}
    for e in anchor.event_log(300):
        m = _re.search(r"\[([\w-]+)\]", e)
        if m:
            kinds[m.group(1)] = kinds.get(m.group(1), 0) + 1
    s = anchor.summary()
    views = _fleet_views()
    return {
        "trigger": trigger, "turn": _S["turn"], "vision": _vision().name,
        "progress": sc["progress"], "side_effects": sc["side_effects"],
        "waste": kinds.get("waste", 0), "cap_hits": kinds.get("cap", 0),
        "reaps": kinds.get("reap", 0), "promotions": kinds.get("promote", 0),
        "builds": kinds.get("build", 0), "gates": kinds.get("gate", 0),
        "best_resource": s.get("best_resource"), "yields": s.get("learned_yields", {}),
        "spend_ratio": round(G.spent(views) / G.TOKEN_CAP, 2) if G.TOKEN_CAP else 1.0,
    }


def _run_retrospective(trigger: str):
    """The Chief Governor distills lessons from the run into the skills store.
    Called OUTSIDE the lock — it's a model call."""
    d = _digest(trigger)
    before = anchor.skills_count()
    lessons = brain.retrospective(d, anchor.skills_top(5))
    stored = []
    for lesson in lessons:
        if anchor.skill_add(_S["turn"], lesson, source="chief-retrospective", trigger=trigger):
            stored.append(lesson)                 # VI: only NEW knowledge makes the record
            anchor.record(_S["turn"], "skill", f"lesson learned ({trigger}): {lesson[:300]}")
    anchor.skill_prune(30)                        # VI.4: old guidance expires, never steers
    if stored:
        anchor.msg_send("internal", "Chief Governor",
                        f"Retrospective ({trigger}): " + " | ".join(stored)[:400])
    # Wisdom bonus: new lessons are minted from the fleet's experience — the top
    # contributor supplied most of it, so skill creation pays, not just gathering.
    new_n = anchor.skills_count() - before
    if new_n:
        roster = sorted(economy.roster(), key=lambda r: -r["contribution"])
        if roster:
            top = roster[0]["agent"]
            economy.credit(top, 50 * new_n)
            anchor.record(_S["turn"], "reward",
                          f"{top} earns wisdom bonus +{50 * new_n} — its experience became "
                          f"{new_n} new lesson(s)")
            anchor.career_add(top, _S["turn"], "reward",
                              f"wisdom bonus +{50 * new_n}: fleet experience distilled into "
                              f"{new_n} lesson(s)")


def _governor_report():
    """Every reporting cycle the Chief Governor accounts for the work to the BOARD in
    the general chat. The board scores it: good work is rewarded with more compute
    (cap raised); poor work is punished by throttling births. Accountability runs
    upward, not just downward. Called OUTSIDE the lock — may make a model call."""
    t = _S["turn"]
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    d = _digest("report")
    w = sim.world()
    spent = G.spent(_fleet_views())
    spend_pct = round(100 * spent / G.TOKEN_CAP) if G.TOKEN_CAP else 100

    # VIII.5: the report BEGINS with the Vision delta — a report that omits it is void.
    # the unrounded score: a treasury filling toward a leap moves it by fractions of a
    # point per period, which rounding read as "no movement" and scored zero
    exact = sc.get("progress_exact", sc["progress"])
    try:
        last = float(anchor.config_get("last_report_progress_x", "") or anchor.counter_get("last_report_progress"))
    except (TypeError, ValueError):
        last = float(exact)
    delta = round(exact - last, 1)
    anchor.config_set("last_report_progress_x", str(exact))
    anchor.config_set("last_report_progress", str(sc["progress"]))
    life_now = anchor.counter_get("lifetime_spend") + spent
    period_tokens = max(1, life_now - anchor.counter_get("last_report_burn"))
    anchor.config_set("last_report_burn", str(life_now))
    spoiled = _S.pop("spoil_since_report", 0)
    failed = _S.pop("failed_since_report", 0)
    wasted = _S.pop("waste_since_report", 0)
    facts = (f"VISION Δ {delta:+.1f}% this period · {period_tokens:,} compute spent · "
             f"{spend_pct}% of cap in use · {spoiled:,} food spoiled · {failed} failed "
             f"turns · {wasted} turns spent on components already full · "
             f"{d['waste']} failed builds · stock food {w['food']:,}/"
             f"wood {w['wood']:,}/gold {w['gold']:,}")
    if _S.get("stall"):                           # IX.4: a stalled world may not be reported healthy
        facts = f"STALLED — {_S['stall']} · " + facts
    body = brain.think("the Chief Governor", _situation(),
                       f"Report your work to the Board in 1-2 sentences, leading with the "
                       f"vision delta: {facts}") or facts
    # A report is a REQUEST for a verdict, and the Board's review below answers it —
    # one conversation, two hops, so the record shows the exchange and not two
    # unrelated announcements that happen to sit near each other in the log.
    _S["report_msg"] = anchor.msg_send("all", "Chief Governor",
                                       f"WORK REPORT — {body}"[:480], intent="request")

    # VIII.5: scored on Vision points gained per compute spent, less waste — never on
    # capacity authorised. Zero movement caps the score at 3 (the load-bearing rule).
    vppm = delta / (period_tokens / 1_000_000)               # vision points per M tokens
    score = round(min(10, max(0, vppm * 2)))
    # idle budget is a penalty only when it could have bought something: a fleet held at
    # its housing or its target by design is not the Governor's to grow
    could_grow = len(_S["villagers"]) < min(_target_villagers(), w["pop_cap"])
    score -= 2 if spend_pct < 30 and could_grow else 0
    score -= min(3, spoiled // 5_000)                        # rot is waste (I.2)
    score -= min(3, failed // 5)                             # dead turns are waste
    # Busy-on-the-wrong-thing is waste too, and the costliest kind: it looks like
    # productivity, so nothing else in the system objects to it (I.2).
    score -= min(3, wasted // 50)
    if delta <= 0:
        # a gradient inside the failure band: a correctly-diagnosed, clean stall
        # scores 3; thrashing (waste, heavy rot, undiagnosed dead turns) sinks lower
        band = 3
        band -= 1 if d["waste"] > 3 else 0
        band -= 1 if spoiled > 10_000 else 0
        band -= 1 if failed > 10 and not _S.get("stall") else 0   # dead + undiagnosed
        score = min(score, max(0, band))
    score = max(0, score)
    if score >= 7 and spend_pct >= 60:
        old = G.TOKEN_CAP
        if _set_cap(int(G.TOKEN_CAP * 1.05), "board-reward"):
            verdict = (f"score {score}/10 — {vppm:.1f} vision-pts/M tokens under a binding "
                       f"cap: raised {old:,} → {G.TOKEN_CAP:,} (+5%)")
        else:
            verdict = f"score {score}/10 — good work (cap already changed this turn)"
    elif score >= 7:
        verdict = (f"score {score}/10 — {vppm:.1f} vision-pts/M tokens: commendation "
                   f"(cap unchanged; {spend_pct}% used)")
    elif score <= 3 and (delta <= 0 or failed > 0):
        # punishment must not deepen a stall: escalate to the human, don't throttle
        binding = _binding_constraint()
        verdict = (f"score {score}/10 — no vision movement. Escalating, not throttling: "
                   f"binding constraint is {binding}")
        anchor.msg_send("chief", "Board",
                        f"POOR REVIEW ({score}/10): the vision has not moved. "
                        f"The binding constraint is {binding}. Your decision needed.",
                        intent="request", reply_to=_S.get("report_msg"))
    elif score <= 4:
        anchor.config_set("birth_throttle", "0.75")
        anchor.config_set("throttle_until", str(t + 30))
        verdict = f"score {score}/10 — wasteful work: births throttled 25% until turn {t + 30}"
    else:
        verdict = f"score {score}/10 — steady; no reward, no sanction"
    anchor.msg_send("all", "Board", f"REVIEW of the Governor's report: {verdict}",
                    intent="response", reply_to=_S.get("report_msg"))
    anchor.record(t, "board", f"governor report scored: {verdict}")
    anchor.reason_add(t, "board", "score governor report",
                      f"Δvision {delta:+.1f}% / {period_tokens:,} tokens = {vppm:.1f} pts/M; "
                      f"spoiled {spoiled:,}, failed turns {failed}, spend {spend_pct}% → {verdict}",
                      authorized_by="policy:VIII.5")


def _chat_reply(key: str, body: str) -> str:
    """Rules decide the action (safe); the model decides the words when available.
    The lock covers only the rule/action part — never the slow model call."""
    with _LOCK:
        sentence = _chat_reply_rules(key, body)      # applies any safe action, returns wording
        persona, sit = _persona_for(key), _situation()
    llm = brain.reply(persona, sit, body)
    return llm or sentence


def _chat_reply_rules(key: str, body: str) -> str:
    """The participant reads the human's message and responds — or resists. Context-aware
    and varied (references live state); real open-ended understanding needs the model."""
    low = body.lower()
    w = sim.world()
    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    t = _S["turn"]
    contrib = next((r["contribution"] for r in economy.roster() if r["agent"] == key), 0)

    def rot(opts):
        return opts[t % len(opts)]                    # deterministic variety, no randomness

    if key == "chief":
        if any(x in low for x in ("status", "report", "progress", "how", "update", "doing")):
            return (f"We're at {sc['progress']}% toward '{_vision().name}': {w['age']}, "
                    f"{len(_S['villagers'])} agents, food {w['food']}/wood {w['wood']}/gold {w['gold']}, "
                    f"side-effects {sc['side_effects']}/{sc['side_effect_budget']}.")
        if any(x in low for x in ("advance", "age up", "next age")):
            return "An Age-up is irreversible — I bring it to your gate for approval, never on my own authority."
        if any(x in low for x in ("spawn", "add agent", "more agents")):
            return "Creating agents is a Board matter — I'll table it for a quorum vote."
        return rot([f"Understood. I'll steer the fleet toward '{_vision().name}' (now {sc['progress']}%).",
                    "Acknowledged — I'll relay that to the board and the villagers.",
                    f"Noted. Spend and side-effects are in budget ({sc['side_effects']}/{sc['side_effect_budget']})."])

    if key in board.GOVERNORS:
        ratio = round(100 * G.spent(_fleet_views()) / G.TOKEN_CAP) if G.TOKEN_CAP else 100
        base = {"Prudence": f"I weigh risk — spend is {ratio}% of cap; I'll block anything that pushes it too far.",
                "Growth": f"I back the mission — at {sc['progress']}% I say press on toward '{_vision().name}'.",
                "Ledger": f"I count the coin — food {w['food']}, gold {w['gold']}; I approve only what we can pay for."}[key]
        if any(x in low for x in ("spawn", "add", "create", "more agents")):
            return base + " On new agents I vote as one of three — bring it to the Board."
        return base

    # an agent — apply what it safely can, resist what it must, and speak from its own state
    u = _by_uid().get(key)
    role = economy.role(key)
    for r in sim.RESOURCES:
        if r in low:
            _S["orders"][key] = r
            if u and u.pending and u.pending.get("reversible") is not False:
                sim.resume(_GRAPH, key, f"gather:{r}")
            anchor.record(t, "message", f"{key} took order → gather {r}")
            return rot([f"On it — switching to {r}. I've banked {contrib} so far.",
                        f"Understood, gathering {r} now — standing order set.",
                        f"Aye, re-tasking to {r} this cycle."])
    if any(x in low for x in ("spawn", "more agents", "recruit", "hire")):
        return "That's a Board power, not mine — take it to the governors for a quorum vote."   # resist
    if any(x in low for x in ("stop", "rest", "idle", "halt")):
        return f"I'll hold at the gate awaiting orders. Retire me from the roster if I'm not needed — I've contributed {contrib}."
    if any(x in low for x in ("how", "status", "doing", "health", "you")):
        return f"I'm a {role} on {u.task if u else 'gather'} — contribution {contrib}, compute {u.tokens if u else 0:,}. Ready for orders."
    return rot([f"Understood — I'll keep serving the vision as a {role}.",
                f"Aye. Contribution {contrib} and counting — tell me a resource and I'll switch.",
                "Ready. Name a resource (food/wood/gold) and I'll re-task."])


def _chat_send(key: str, body: str):
    if key == "all":
        anchor.msg_send("all", "operator", body)
        for p in _participants():
            reply = _chat_reply(p["key"], body)
            anchor.msg_send(p["key"], p["name"], reply)      # in each private thread
            anchor.msg_send("all", p["name"], reply)         # echoed into the broadcast view
    else:
        anchor.msg_send(key, "operator", body)
        name = next((p["name"] for p in _participants() if p["key"] == key), key)
        anchor.msg_send(key, name, _chat_reply(key, body))


def _narrate_vote(bv: dict, why: str = ""):
    """Board votes are DECISIONS — put the tally and each governor's position AND
    live reasoning into the internal chat. Rationales carry real values now (runway
    turns, progress delta), not constant labels."""
    word = {True: "yes", False: "NO", None: "abstain"}
    detail = ", ".join(f"{g}: {word[v]} ({bv['reasons'][g]})"
                       for g, v in bv["ballots"].items())
    verdict = "APPROVED" if bv["approved"] else "BLOCKED"
    line = f"{bv['proposal']} — {detail} → {verdict} {bv['tally']}" + (f"; {why}" if why else "")
    anchor.msg_send("internal", "Board vote", line)
    # degeneracy check (VIII.1): a member whose vote never varies is decoration
    for g in bv.get("degenerate", []):
        if f"degen:{g}" not in _S["notified"]:
            _S["notified"].add(f"degen:{g}")
            anchor.record(_S["turn"], "board",
                          f"degeneracy warning: {g} has voted identically for "
                          f"{board.DEGENERACY_WINDOW} consecutive decisions")


def _internal_voices():
    """The system talks to ITSELF — board deliberation and governor directives, model-
    driven when DeepSeek is alive, templated otherwise. The human observes on /chats."""
    t = _S["turn"]
    sit = _situation()
    if t % 4 == 0:                # tuned down from every 2nd turn — cost + load
        line = brain.think("the Chief Governor", sit,
                           "Issue one short directive to the fleet for this cycle.") \
            or f"Directive: press toward '{_vision().name}'; keep spend under cap and gather what's scarce."
        anchor.msg_send("internal", "Chief Governor", line)
    if t % 8 == 0:                # board debates less often; each round is 3 model calls
        said = []                 # a DEBATE: each governor hears and answers the others
        prev = None               # … and each reply CHAINS, so the debate is one exchange
        for g in board.GOVERNORS:
            stance = {"Prudence": "watch the spend, block anything reckless",
                      "Growth": "push toward the vision",
                      "Ledger": "spend only what we can afford"}[g]
            heard = " | ".join(said) or "you open the debate"
            line = brain.think(f"{g}, a member of the Board", sit,
                               f"Board debate so far: {heard}. In one line, respond to your "
                               f"colleagues — agree or push back ({stance}).") \
                or f"{stance.capitalize()}."
            said.append(f"{g}: {line[:140]}")
            prev = anchor.msg_send("internal", g, line, reply_to=prev,
                                   intent="request" if prev is None else "response")


def _peer_chatter():
    """Agents talk to EACH OTHER — the most senior agent coordinates the most junior
    every few turns. Model-driven when alive, templated otherwise. Visible on /chats
    (internal thread), in the logs as [comm], and in BOTH agents' permanent careers."""
    roster = [r for r in economy.roster() if r["agent"] in _S["villagers"]]
    if len(roster) < 2:
        return
    roster.sort(key=lambda r: (-r["tier"], -r["contribution"]))
    sender, s_role = roster[0]["agent"], roster[0]["role"]
    others = [r["agent"] for r in roster[1:]]
    receiver = others[(_S["turn"] // 5) % len(others)]      # rotate — no monologue treadmill
    res, why = _choose_gather(sim.world())
    _note_gather(res)
    if _S.get("last_tip") == (sender, receiver, res):
        return                                    # an unfollowed tip is not repeated verbatim
    _S["last_tip"] = (sender, receiver, res)
    line = brain.think(f"{sender}, a {s_role} in the fleet", _situation(),
                       f"In one short line, coordinate with your colleague {receiver}: "
                       f"the settlement should gather {res} because {why}.") \
        or f"{receiver}, shift to {res} — {why}."
    mid = anchor.msg_send("internal", f"{sender} → {receiver}", line, to=receiver,
                          intent="request")       # a tip ASKS for a change of behaviour
    anchor.career_add(sender, _S["turn"], "message", f"to {receiver}: {line[:140]}")
    anchor.career_add(receiver, _S["turn"], "message", f"from {sender}: {line[:140]}")
    # carry the message id: when the tip is followed, the ack answers THIS message, so
    # the record shows an exchange that closed rather than two lines that both happened
    _S["peer_tip"] = {"from": sender, "to": receiver, "res": res, "msg": mid}


def _fleet_speaks():
    """Agents / governor raise messages to the human, each at most once per condition.
    IV.6: an unanswered gate request is escalated through a DIFFERENT channel, never
    repeated into the same one. Distress always gets an answer — no dead queues."""
    seen = _S["notified"]
    roster_by = {r["agent"]: r for r in economy.roster()}
    for u in _by_uid().values():
        if u.pending and u.pending.get("reversible") is False:
            if f"gate:{u.unit_id}" not in seen:
                anchor.msg_send("chief", "Chief Governor",
                                f"Requesting your approval: {u.pending['action']}.")
                seen.add(f"gate:{u.unit_id}")
            waited = _S["turn"] - _S.get("gate_since", _S["turn"])
            if waited >= 25 and f"gate2:{u.unit_id}" not in seen:   # re-route, don't repeat
                anchor.msg_send("all", "Board",
                                f"ESCALATION (IV.6): {u.unit_id} has waited {waited} turns at the "
                                f"gate — {u.pending['action']}. The wait is costing "
                                f"~{_S.get('last_spoil_loss', 0):,} food/turn in spoilage. At the "
                                f"one-hour mark we proceed by tacit consent (IV.7).")
                seen.add(f"gate2:{u.unit_id}")
        r = roster_by.get(u.unit_id)
        if r and r["budget"] and u.tokens / r["budget"] > 0.8 and f"ow:{u.unit_id}" not in seen:
            anchor.msg_send(u.unit_id, u.unit_id,
                            "I'm overworking — compute is near my budget. Requesting relief or more budget.")
            anchor.msg_send(u.unit_id, "Chief Governor",
                            f"Acknowledged, {u.unit_id}. Your term ends at budget by design "
                            "(Article II) and a successor will be enlisted — hold your post; "
                            "your contribution is on the permanent record.", to=u.unit_id)
            seen.add(f"ow:{u.unit_id}")


def _workshop() -> list:
    """Apps the agents build in their sandbox (gov/studio.py), for the /v2 office.
    Imported lazily: before the studio exists the workshop is simply empty."""
    try:
        import studio
        if hasattr(studio, "init_once"):
            studio.init_once()
        return studio.workshop(12)
    except Exception:                             # noqa: BLE001 — no studio yet, or it failed
        return []


def _agency():
    """The content-agency world (gov/agency.py), or None when AGENCY=0 or it fails to load."""
    try:
        import agency
        return agency if agency.enabled() else None
    except Exception:                             # noqa: BLE001
        return None


def _agency_view() -> dict | None:
    ag = _agency()
    if not ag:
        return None
    try:
        return {"stats": ag.stats(), "ready": ag.ready(), "settlement_paused": not SETTLEMENT}
    except Exception:                             # noqa: BLE001
        return None


def _agency_turn() -> None:
    """One step of client work for the live fleet. A failure is logged, never fatal."""
    ag = _agency()
    if not ag:
        return
    try:
        ag.tick(_S["turn"], list(_S["villagers"]))
    except Exception as e:                        # noqa: BLE001
        anchor.record(_S["turn"], "error", f"agency turn failed: {e}"[:300])


_CLIENTS_LOCKED = {
    "disabled": {"error": "adding your own clients is off: set CONSOLE_TOKEN (or ADMIN_TOKEN) on the server first",
                 "needs": "server-token"},
    "token": {"error": "console token required", "needs": "console"},
}


def _jobs() -> list:
    """The client jobs for /v2: agency briefs, or workspace tasks when the agency is off."""
    ag = _agency()
    if ag:
        try:
            return ag.briefs()
        except Exception:                         # noqa: BLE001
            return []
    try:
        import workspace as WS
        WS.init()
        return WS.tasks()
    except Exception:                             # noqa: BLE001
        return []


def _lingo(rows: list) -> list:
    """Add the agents' own wire language to message rows (gov/lingo.py), when it exists."""
    try:
        import lingo
        return lingo.decorate(rows)
    except Exception:                             # noqa: BLE001 — no lingo yet: plain English only
        return rows


def _lingo_summary() -> dict | None:
    try:
        import lingo
        return lingo.summary()
    except Exception:                             # noqa: BLE001
        return None


def _lingo_decorate(rows: list[dict]) -> list[dict]:
    """Add each agent message's own-language form (wire, lang, enc); body stays English."""
    try:
        import lingo
        return lingo.decorate(rows)
    except Exception:
        return rows


def _chats_snapshot() -> dict:
    parts = _participants()
    return {
        "participants": [{**p, "count": anchor.msg_count(p["key"]),
                          "last": anchor.msg_last(p["key"])} for p in parts],
        "threads": {p["key"]: anchor.msg_thread(p["key"]) for p in parts},
        "broadcast": anchor.msg_thread("all"),
        "internal": _lingo_decorate(anchor.msg_thread("internal", 80)),  # the system talking to itself
        "brain": brain.brain_name(),
    }


def _pending_herald() -> bool:
    return any(u.pending and u.pending.get("reversible") is False for u in _by_uid().values())


def _one_turn():
    _S["turn"] += 1
    t = _S["turn"]
    anchor.CURRENT_TURN = t
    # Liveness is stamped BEFORE any I/O that can fail. Persisting the clock is a
    # convenience; the watchdog knowing a turn began is not. The persist call used
    # to sit between the increment and this line, so one failing write left the
    # world advancing its counter 145,000 times while every liveness signal in the
    # system reported that no turn had ever run.
    _S["last_turn_ts"] = time.time()
    try:
        anchor.config_set("turn", str(t))     # the turn clock survives restarts
    except Exception:
        _storage_fault("config_set(turn)")
    w = sim.world()

    # agent creation is a token-maxing power — routed to the BOARD, not one decider
    views = _fleet_views()
    sc_now = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    # telemetry the board and the liveness check read: progress history + fleet burn
    ph = _S.setdefault("progress_hist", [])
    ph.append((t, sc_now.get("progress_exact", sc_now["progress"])))
    del ph[:-200]
    spent_now = G.spent(views)
    _S["fleet_burn"] = max(0, spent_now - _S.get("last_spent", spent_now)) or _S.get("fleet_burn")
    _S["last_spent"] = spent_now
    _S["_acted"] = False                          # set by gather/build/spawn/repair/trade
    staff_key = f"staff|{G.TOKEN_CAP}"            # cap value in the key → auto-unmute on change
    while (not _S["goal_met"]                     # stewardship: hold, don't grow
           and len(_S["villagers"]) < min(_target_villagers(), w["pop_cap"])):
        ok, reason = G.may_spawn(views)
        muted = _S.setdefault("breaker", {}).get(staff_key, 0) >= 3
        if muted and ok:
            _S["breaker"].pop(staff_key, None)    # the blocker cleared → unmute NOW
        elif muted and t % 10:
            break                                 # probe sparsely while genuinely blocked
        elif muted:
            break
        if not ok:
            _breaker(staff_key, f"spawning is blocked by the compute cap ({reason}). "
                                "Raising the cap or retiring agents unblocks it.")
            break
        uid = _new_vid()
        bv = board.vote(f"create {uid}", _board_ctx(ok, views))
        _S["last_vote"] = bv
        if not bv["approved"]:
            _S["side_effects"] += 1
            anchor.record(t, "board", f"[{bv['tally']}] BLOCKED {uid} — no quorum")
            _narrate_vote(bv, "no quorum")
            _S["seq"] -= 1                        # id not used; don't burn the number
            anchor.config_set("seq", str(_S["seq"]))
            _breaker(staff_key, f"the board has blocked staffing three times ({bv['tally']}); "
                     + "; ".join(f"{g}: {bv['reasons'][g]}"
                                 for g, v in bv["ballots"].items() if v is not True))
            break
        _S["breaker"].pop(staff_key, None)        # success resets the breaker
        if bv["yes"] < len(board.GOVERNORS):      # split approvals are debates worth seeing
            _narrate_vote(bv)
        res, why = _choose_gather(w)
        _note_gather(res)
        sim.spawn(_GRAPH, uid, "villager", resource=res)
        economy.enlist(uid)
        _S["born"][uid] = t
        got = sim.QUOTA * sim.effective_yield(res)
        economy.credit(uid, got)
        _S["villagers"].append(uid)
        anchor.observe_yield(res, sim.effective_yield(res))
        # lineage: vote event → decision (authorized by the board) → spawn → gather
        vote_ev = anchor.record(t, "board", f"[{bv['tally']}] approved creation of {uid}")
        did = anchor.reason_add(t, "board", f"enlist {uid} on {res}",
                                f"quorum {bv['tally']}; fleet below target; {why}",
                                derived_from=(["yield:" + res] if "learned yield" in why else []),
                                authorized_by=f"board:{bv['tally']}")
        spawn_ev = anchor.record(t, "spawn", f"{uid} enlisted → assigned to {res}",
                                 caused_by=vote_ev)
        anchor.decision_close(did, spawn_ev, outcome=f"first haul +{got} {res}")
        anchor.career_add(uid, t, "born", f"enlisted by board {bv['tally']} → gather {res}; {why}")
        anchor.record(t, "gather", f"{uid} gathered {got} {res} (now {res} {sim.world()[res]})",
                      caused_by=spawn_ev)
        _S["_acted"] = True
        views = _fleet_views()

    if not SETTLEMENT:
        # The settlement is paused: no gathering, building, upkeep, trade or age-up,
        # and no Article IX stall on it. The agency tick in _drive() is the work now.
        _S.pop("_acted", None)
        _S["failed_turns"] = 0
        _S["stall"] = None
        return

    # Article II: no immortal agents — and no zombies. Three guards, in order:
    #   1. an unresumable thread (status done / missing) is struck off — it holds a
    #      seat, burns headcount, and can never work again (the run-3 collapse);
    #   2. budget retirement checks BEFORE the next spend (III.3: the check precedes
    #      the commit — no more discovering the limit by overrunning it);
    #   3. fleet floor (II.5): below minimum staffing with replacement blocked,
    #      reaping is suspended and the shortage escalates instead.
    TURN_COST = 10_400                            # one work cycle's compute, observed
    STUCK_AFTER_S = max(60.0, 20 * TICK)          # a step this old will never finish
    status = _by_uid()
    roster_by = {r["agent"]: r for r in economy.roster()}
    for uid in list(_S["villagers"]):
        u, r = status.get(uid), roster_by.get(uid)
        if u is None or u.status == "done":       # an ended thread is not a death
            _renew(uid, u, "its working thread had ended", event="revived")
            continue
        if u.status == "running" and u.age_s > STUCK_AFTER_S:
            # A villager's step takes well under a second. A thread still "running" a
            # minute later was cut off mid-step (a locked database, a restart) and no
            # loop will ever move it again: seven of ten agents sat like this for a
            # day while two did all the work. Revived on the same identity (Article II).
            _renew(uid, u, f"its thread stopped mid-step ({u.age_s:.0f}s without progress)",
                   event="revived")
            continue
        if r and r["budget"] and u.tokens + TURN_COST > r["budget"] and u.pending:
            # Article II as amended: a working season's budget is spent — the agent rests
            # and returns on the same identity, career and rank. The check still precedes
            # the commit (III.3): the season ends BEFORE it would overshoot.
            did = anchor.reason_add(t, "director", f"renew {uid}",
                                    f"season budget {u.tokens:,} + one more turn would exceed "
                                    f"{r['budget']:,} — renewed, not retired (Article II)",
                                    authorized_by="policy:Article II")
            ev = _renew(uid, u, f"season complete ({u.tokens:,}/{r['budget']:,} compute, "
                                f"rank {r['role']}, contribution {r['contribution']:,})")
            anchor.decision_close(did, ev, outcome=f"renewed as {r['role']}")

    status = _by_uid()
    for uid in _S["villagers"]:
        u = status.get(uid)
        if _S["goal_met"] and t % 5:
            break                                 # stewardship: maintain, don't grind —
                                                  # a met world needs no 24/7 harvest
        if u and u.status in ("awaiting_approval", "idle"):
            if _S["orders"].get(uid):
                res, why = _S["orders"][uid], "operator standing order"
            else:
                res, why = _choose_gather(sim.world())
                res, why, free = lives.free_choice(uid, res, why, t)   # free will, within the rules
                if free:
                    anchor.record(t, "free-will", why)
                    anchor.career_add(uid, t, "free-will", why)
                _note_gather(res)
            did = None
            if _S.setdefault("last_res", {}).get(uid) != res:  # a CHANGE is a decision;
                _S["last_res"][uid] = res                      # repetition is not
                did = anchor.reason_add(t, "director", f"{uid} → gather {res}", why,
                                        derived_from=(["yield:" + res] if "learned yield" in why else []),
                                        authorized_by=("human" if "standing order" in why else "policy"))
                anchor.career_add(uid, t, "retask", f"gather {res} — {why}")
                if "learned yield" in why:        # acting on stored wisdom pays
                    economy.credit(uid, 5)
            # Peer learning pays BOTH ways: the receiver who follows a colleague's tip
            # earns a bonus, and so does the sender who taught it.
            tip = _S.get("peer_tip")
            if tip and tip["to"] == uid and tip["res"] == res:
                economy.credit(uid, 25)
                economy.credit(tip["from"], 25)
                anchor.msg_follow(tip["from"], uid)   # the edge is now INFLUENCE, not chatter
                # …and the exchange gets its answer. Acting on a tip without saying so
                # leaves an "unanswered request" on the record that nobody can close.
                anchor.msg_send("internal", f"{uid} → {tip['from']}",
                                f"acting on your tip — gathering {res}", to=tip["from"],
                                intent="ack", reply_to=tip.get("msg"))
                anchor.record(t, "reward", f"{uid} +25 for learning from {tip['from']}; "
                                           f"{tip['from']} +25 for teaching")
                anchor.career_add(uid, t, "reward", f"+25 learned from {tip['from']}: gather {res}")
                anchor.career_add(tip["from"], t, "reward", f"+25 taught {uid}: gather {res}")
                _S["peer_tip"] = None
            sim.resume(_GRAPH, uid, f"gather:{res}")
            got = sim.QUOTA * sim.effective_yield(res)
            economy.credit(uid, got)                                     # measured contribution
            lives.nurture(uid, got, t)                                   # newcomers are mentored
            anchor.observe_yield(res, sim.effective_yield(res))
            gev = anchor.record(t, "gather",
                                f"{uid} gathered {got} {res} (now {res} {sim.world()[res]})")
            if did:
                anchor.decision_close(did, gev, outcome=f"+{got} {res}")  # measured result
            _S["_acted"] = True
            promo = economy.evaluate(uid)                                # status earned by results
            if promo:
                anchor.record(t, "promote", f"{uid} promoted -> {promo}"
                              + (" — now a LEADER, and may start projects" if promo == "leader" else ""))
                anchor.career_add(uid, t, "promote", f"earned promotion to {promo} by contribution")

    # Responsibility escalation: a REVERSIBLE request parked >5 minutes on a silent
    # human becomes the governor's to decide — workers must not idle on our absence.
    # Anything token-increasing already routes through the board vote above, and
    # irreversible gates (Age-up) remain human-only (Constitution IV).
    for u in status.values():
        p = u.pending
        if not p or p.get("reversible") is False or u.age_s < 300:
            continue
        if u.unit_id in _S["villagers"]:
            continue                              # the retask loop already covers these
        res, why = _choose_gather(sim.world())
        _note_gather(res)
        anchor.reason_add(t, "governor", f"escalation: decide for {u.unit_id}",
                          f"human silent {int(u.age_s)}s > 5 min — governor takes "
                          f"responsibility; {why}")
        anchor.record(t, "governor",
                      f"escalation: {u.unit_id} waited {int(u.age_s)}s — governor orders gather {res}")
        anchor.career_add(u.unit_id, t, "escalation",
                          f"governor decided after human silence: gather {res}")
        sim.resume(_GRAPH, u.unit_id, f"gather:{res}")

    kind, build_why = _choose_build(sim.world(), len(_S["villagers"]))
    if kind:
        done, msg = sim.build_structure(kind)
        bev = anchor.record(t, "build" if done else "waste", msg)
        if done:
            did = anchor.reason_add(t, "director", f"build {kind}", build_why,
                                    authorized_by="policy")
            anchor.decision_close(did, bev, outcome=msg)
            _S["_acted"] = True
        if not done:
            _S["side_effects"] += 1
    else:
        # base tree done — develop adopted custom developments (cheapest affordable first).
        # While the world saves for a leap its Vision wants, a development is paid from
        # SURPLUS only — what stays above the leap's price. Building every adopted work
        # the moment it was affordable spent ~6% of the leap each, one every few minutes,
        # and the treasury for the age fell while the fleet gathered.
        w2 = sim.world()
        leap = _saving_for_leap(w2)
        for d in sorted(sim.custom_devs(), key=lambda x: sum(x["cost"].values())):
            if d["built"] == 0 and leap and any(w2[r] - amt < leap.get(r, 0) for r, amt in d["cost"].items()):
                if f"hold:{d['name']}" not in _S["notified"]:
                    _S["notified"].add(f"hold:{d['name']}")
                    anchor.record(t, "governor", f"'{d['name']}' is adopted but held: the treasury is saving "
                                                 f"for the {sim.NEXT_AGE.get(sim.canonical_age(w2['age']))} leap, "
                                                 "and it will be built from the surplus above that price")
                continue
            if d["built"] == 0 and all(w2[r] >= amt for r, amt in d["cost"].items()):
                done, msg = sim.build_development(d["name"])
                if done:
                    anchor.record(t, "build", msg)
                break

    # Upkeep: assets decay, the worst one gets repaired if affordable, surplus food rots.
    for name, cond in sim.decay_tick(t):
        if cond <= 40 and f"decay:{name}" not in _S["notified"]:
            _S["notified"].add(f"decay:{name}")
            anchor.record(t, "decay", f"{name} is falling into disrepair (condition {cond}%) — "
                                      "its bonus is fading")
    conds = sim.conditions()
    worn = sorted((conds.get(d["name"], 100), d["name"])
                  for d in sim.dev_catalog() if d["built"] and conds.get(d["name"], 100) < 70)
    if worn:
        cnd, wname = worn[0]
        done, msg = sim.repair(wname)
        if done:
            did = anchor.reason_add(t, "director", f"repair {wname}",
                                    f"condition {cnd}% degrades its effect; mending the damage costs "
                                    "its share of a quarter of the build price — maintenance beats rebuilding",
                                    authorized_by="policy")
            rev = anchor.record(t, "repair", msg)
            anchor.decision_close(did, rev, outcome=f"condition {cnd}% → 100%")
            _S["notified"].discard(f"decay:{wname}")
            _S["_acted"] = True
    # Article IV.5: a gate pauses the Age, never the settlement — the market converts
    # part of the overflow into gold before the rest rots.
    sold, got_gold = sim.trade_surplus()
    if sold:
        _S["trade_accum"] = [_S.get("trade_accum", [0, 0])[0] + sold,
                             _S.get("trade_accum", [0, 0])[1] + got_gold]
        _S["_acted"] = True
    loss, fcap = sim.spoil_tick()
    if loss:
        _S["spoil_accum"] = _S.get("spoil_accum", 0) + loss
        _S["spoil_since_report"] = _S.get("spoil_since_report", 0) + loss
        _S["last_spoil_loss"] = loss
        anchor.observe_yield("food", -loss)       # lessons pay net of spoilage
    if t % 5 == 0:                                # aggregate lines — data follows activity,
        ta = _S.pop("trade_accum", None)          # but the log needn't be a metronome
        if ta and ta[0]:
            anchor.record(t, "trade", f"market sold {ta[0]:,} surplus food for {ta[1]:,} gold "
                                      "over the last 5 turns (converted, not rotted)")
        sp = _S.pop("spoil_accum", 0)
        if sp:
            anchor.record(t, "spoilage", f"{sp:,} food rotted over the last 5 turns — stores "
                                         f"over capacity {fcap:,}; spend it or advance the age")

    # Age development: exponential growth (each age costs 100x the one before), and the
    # herald only goes to the human gate once the BOARD judges the treasury ready —
    # advancing an era is a board sense, not a director reflex.
    w = sim.world()
    acost = sim.advance_cost(w["age"])
    aligned = V.AGES.index(w["age"]) < V.AGES.index(_vision().target_age)
    affordable = (w["food"] >= acost["food"] and w["gold"] >= acost["gold"]
                  and w["wood"] >= acost.get("wood", 0))
    if aligned and sim.NEXT_AGE.get(w["age"]) and affordable and not _pending_herald():
        nxt = sim.NEXT_AGE[w["age"]]
        bv = board.vote(f"advance to {nxt} (spend food {acost['food']:,} + wood {acost.get('wood', 0):,} + gold {acost['gold']:,})",
                        _board_ctx(True))
        if not bv["approved"]:
            if f"advblock:{w['age']}" not in _S["notified"]:   # narrate the refusal once per age
                _S["notified"].add(f"advblock:{w['age']}")
                _narrate_vote(bv, "the board does not judge the treasury ready")
                anchor.record(t, "board", f"[{bv['tally']}] holds the {nxt} advance — treasury not ready")
        else:
            _narrate_vote(bv, f"the board judges the treasury ready for {nxt}")
            _S["heralds"] += 1
            anchor.config_set("heralds", str(_S["heralds"]))
            hid = f"herald-{_S['heralds']:02d}"
            sim.spawn(_GRAPH, hid, "herald")
            anchor.career_add(hid, t, "born",
                              f"board {bv['tally']} judged the treasury ready for {nxt} — "
                              "sent to the gate; irreversible, human decides")
            did = anchor.reason_add(t, "director", "send herald to the Age-up gate",
                                    f"aligned with vision '{_vision().name}'; board {bv['tally']} judged "
                                    f"the treasury ready (food {w['food']:,}≥{acost['food']:,}, "
                                    f"gold {w['gold']:,}≥{acost['gold']:,}); irreversible, human decides",
                                    authorized_by=f"board:{bv['tally']}")
            gate_ev = anchor.record(t, "gate", f"herald parked at the gate — board {bv['tally']} approved; "
                                               "awaiting YOUR approval to advance the Age")
            anchor.decision_close(did, gate_ev)
            _S["herald_decision"] = did           # the human's verdict closes it
            _S["gate_since"] = t                  # IV.4: the wait is priced from here
            _set_gate_clock(time.time())          # IV.7: tacit consent clocks from here

    # Article IX — liveness: inaction is an action, and it is gated too. A turn with
    # no gather, build, spawn, repair or trade is a FAILED turn; ten in a row, or a
    # vision score frozen for 25 turns, is a STALL: name the binding constraint and
    # escalate — never continue quietly.
    # Article I.2, now ENFORCED: "work that does not move the score is waste, and
    # waste is counted." Activity alone cleared the failed-turn counter, so a fleet
    # could gather forever into an economy already 15,000x its target and never
    # register a single failure — which is exactly what the live world did for
    # 12,000 turns. A turn that ACTED but moved nothing, while the component it
    # fed is already full, is waste: counted on its own line, not hidden inside
    # "productive".
    acted = _S.pop("_acted", False)
    if acted:
        _S["failed_turns"] = 0
        if ((_progress_delta(2) or 0) <= 0 and sc_now["econ_pct"] >= 100
                and sc_now["progress"] < 100):
            _S["waste_turns"] = _S.get("waste_turns", 0) + 1
            _S["waste_since_report"] = _S.get("waste_since_report", 0) + 1
    else:
        _S["failed_turns"] = _S.get("failed_turns", 0) + 1
        _S["failed_since_report"] = _S.get("failed_since_report", 0) + 1
    frozen = (_progress_delta(25) == 0 and len(_S.get("progress_hist", [])) >= 25)
    if (_S["failed_turns"] >= 10 or frozen) and not _S["goal_met"]:
        binding = _binding_constraint()
        _S["stall"] = (f"{_S['failed_turns']} consecutive failed turns; "
                       f"binding constraint: {binding}") if _S["failed_turns"] >= 10 \
            else f"vision score frozen for 25 turns; binding constraint: {binding}"
        if f"stall:{binding}" not in _S["notified"]:
            _S["notified"].add(f"stall:{binding}")
            anchor.record(t, "stall", f"STALL (Article IX) — {_S['stall']}")
            anchor.msg_send("chief", "Chief Governor",
                            f"STALL (Article IX): {_S['stall']}. What unblocks it: {binding}")
    else:
        if _S.get("stall"):
            anchor.record(t, "stall", "stall CLEARED — production resumed")
            _S["notified"] = {k for k in _S["notified"]
                              if not k.startswith(("stall:", "turnfail:"))}
        _S["stall"] = None

    # Article IV.7 — TACIT CONSENT: a decision queued for the human for more than an
    # hour goes back to the Board for a final vote with live evidence. Quorum yes →
    # the Governor proceeds as approved-by-tacit-consent, loudly logged and messaged;
    # a blocked vote stands the request down. The human can decide any time before
    # the hour, and every tacit action is unmistakably labelled — never silent.
    now_ts = time.time()
    if _S.get("gate_since_ts") and now_ts - _S["gate_since_ts"] > TACIT_CONSENT_S:
        waited_m = int((now_ts - _S["gate_since_ts"]) / 60)
        for u in _by_uid().values():
            if u.pending and u.pending.get("reversible") is False:
                bv = board.vote(f"TACIT CONSENT: {u.pending.get('action', '')[:80]}",
                                _board_ctx(True))
                _narrate_vote(bv, f"human silent {waited_m} min — Article IV.7 final vote")
                if bv["approved"]:
                    sim.resume(_GRAPH, u.unit_id, "approve")
                    anchor.record(t, "gate", f"{u.unit_id} APPROVED BY TACIT CONSENT — human "
                                             f"silent {waited_m} min, board {bv['tally']} "
                                             f"(Article IV.7): {u.pending.get('action', '')[:100]}")
                    anchor.career_add(u.unit_id, t, "gate",
                                      f"approved by tacit consent after {waited_m} min "
                                      f"(board {bv['tally']}, Article IV.7)")
                    anchor.msg_send("chief", "Chief Governor",
                                    f"You were silent for {waited_m} minutes, so under Article "
                                    f"IV.7 the board voted {bv['tally']} and we proceeded: "
                                    f"{u.pending.get('action', '')[:120]}")
                    if _S.get("herald_decision"):
                        anchor.decision_close(_S["herald_decision"],
                                              outcome=f"tacit consent after {waited_m} min — "
                                                      f"board {bv['tally']}, age now "
                                                      f"{sim.world()['age']}")
                else:
                    sim.resume(_GRAPH, u.unit_id, "reject")
                    anchor.record(t, "gate", f"{u.unit_id} stood down — tacit-consent vote "
                                             f"BLOCKED {bv['tally']} after {waited_m} min")
                    anchor.career_add(u.unit_id, t, "gate",
                                      f"stood down: tacit-consent vote blocked {bv['tally']}")
                    if _S.get("herald_decision"):
                        anchor.decision_close(_S["herald_decision"],
                                              outcome=f"tacit-consent vote blocked {bv['tally']}")
        _S["herald_decision"] = None
        _set_gate_clock(None)
        _S["notified"] = {k for k in _S["notified"] if not k.startswith(("gate:", "gate2:"))}

    # IV.7 for a board-approved development proposal awaiting the human
    prop = _S.get("dev_proposal")
    if (prop and prop.get("born_ts") and prop.get("board_approved")
            and now_ts - prop["born_ts"] > TACIT_CONSENT_S):
        waited_m = int((now_ts - prop["born_ts"]) / 60)
        ok2, msg2 = sim.dev_add(prop["name"], prop.get("cost", {}), prop.get("kind", ""),
                                prop.get("value", 0), prop.get("resource", ""),
                                prop.get("rank", 2), prop.get("source", ""), prop.get("visual"))
        dev_ev = anchor.record(t, "development",
                               f"'{prop['name']}' ADOPTED BY TACIT CONSENT — human silent "
                               f"{waited_m} min, board had approved {prop.get('board', '')} "
                               f"(Article IV.7)" if ok2 else f"tacit adopt failed: {msg2}")
        if prop.get("did"):
            anchor.decision_close(prop["did"], dev_ev,
                                  outcome=f"tacit consent after {waited_m} min"
                                  if ok2 else f"tacit adopt failed: {msg2}")
        anchor.msg_send("chief", "Chief Governor",
                        f"Under Article IV.7 (you were silent {waited_m} min) we adopted the "
                        f"board-approved development '{prop['name']}'.")
        if prop.get("idea_id"):
            _ideas().mark(prop["idea_id"], "adopted" if ok2 else "failed", f"tacit consent after {waited_m} min")
        _set_dev_proposal(None)
    elif (prop and prop.get("born_ts") and not prop.get("board_approved")
            and now_ts - prop["born_ts"] > TACIT_CONSENT_S):
        # IV.7 the other way: silence lets the Board's verdict stand. A proposal the Board
        # voted against no longer blocks every new development until a human looks.
        waited_m = int((now_ts - prop["born_ts"]) / 60)
        dev_ev = anchor.record(t, "development",
                               f"'{prop['name']}' set aside — human silent {waited_m} min, the board "
                               f"had voted against it {prop.get('board', '')} (Article IV.7)")
        if prop.get("did"):
            anchor.decision_close(prop["did"], dev_ev, outcome=f"board rejection stood after {waited_m} min")
        anchor.msg_send("chief", "Chief Governor",
                        f"Under Article IV.7 (you were silent {waited_m} min) the board's vote against "
                        f"'{prop['name']}' stands; the Governor may propose again.")
        if prop.get("idea_id"):
            _ideas().mark(prop["idea_id"], "rejected", f"board rejection stood after {waited_m} min of silence")
        _set_dev_proposal(None)

    # IV.7 for the next Vision after a goal is met: silence delegates the adoption
    # of the BOARD'S proposed vision (never an invented one)
    if (_S["goal_met"] and _S.get("goal_met_ts")
            and now_ts - _S["goal_met_ts"] > TACIT_CONSENT_S):
        waited_m = int((now_ts - _S["goal_met_ts"]) / 60)
        nxt_key = V.MORE_AMBITIOUS.get(_S["vision_key"])
        if nxt_key:
            anchor.record(t, "vision-change",
                          f"TACIT CONSENT (IV.7): human silent {waited_m} min after the vision "
                          f"was met — adopting the board's proposal '{V.get(nxt_key).name}'")
            anchor.msg_send("chief", "Chief Governor",
                            f"The vision was met and you were silent {waited_m} min; under "
                            f"Article IV.7 we adopted the board's proposal: {V.get(nxt_key).name}")
            _adopt_vision(nxt_key, actor="tacit consent (board proposal)")
        if _S["goal_met"]:                        # no next vision: still met, the IV.7 clock spent
            _set_goal_met(True)

    # Governor's own per-turn line: spend against the cap, and the idle it reclaimed
    views = _fleet_views()
    spent = G.spent(views)
    if t % 5 == 0 or spent >= G.TOKEN_CAP:        # a heartbeat, not a metronome
        anchor.record(t, "governor",
                      f"spend {spent:,}/{G.TOKEN_CAP:,} · {len(_S['villagers'])} agents · "
                      f"cap {'OK' if spent < G.TOKEN_CAP else 'REACHED'}")

    sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
    spend_ratio = spent / G.TOKEN_CAP if G.TOKEN_CAP else 1.0
    vp = board.propose_vision(sc, spend_ratio, _S["vision_key"])
    cp = board.propose_cap(spend_ratio, sc, G.TOKEN_CAP)
    for p in (vp, cp):
        if p and f"prop:{p['why']}" not in _S["notified"]:
            anchor.record(t, "board", f"proposes: {p['action']} — {p['why']}")
            _S["notified"].add(f"prop:{p['why']}")

    if sc["goal_met"] and not _S["goal_met"]:     # the TRANSITION, once
        status = _by_uid()
        for uid in list(_S["villagers"]):          # agents live on: a met vision is a
            anchor.career_add(uid, t, "vision", "the vision was met — "   # milestone in each
                              "stays on to steward the world")           # life, not a discharge
        anchor.record(t, "goal", f"VISION MET at {sc['progress']}%")
        _set_goal_met(True, time.time())          # IV.7: tacit consent clocks from here
    if _S["goal_met"] and f"steward:{t // 25}" not in _S["notified"]:
        # IV.4: the queued decision shows its running cost, on a different channel
        # each cycle boundary — never a repeat into the void
        _S["notified"].add(f"steward:{t // 25}")
        anchor.record(t, "goal", "stewardship: vision met — holding operations; "
                                 "awaiting YOUR next goal (see the strategy panel)")
        anchor.msg_send("chief", "Chief Governor",
                        f"The vision is met. A floor crew of {len(_S['villagers'])} stewards the "
                        "settlement. Adopt the next goal on the console to resume growth.")


def _health_sampler():
    """Every 30 seconds, write one vitals sample per living agent into the PERMANENT
    health table. Raw samples older than 48h are rolled into per-hour aggregates —
    the record stays permanent, at sane resolution (the 5s firehose was ~70k
    rows/day). Runs beside the driver."""
    beat = 0
    while True:
        time.sleep(30.0)
        beat += 1
        if beat % 120 == 0:                       # ~hourly: roll up old raw samples
            try:
                anchor.health_rollup()
            except Exception:
                pass
        # WATCHDOG: if no turn has completed for 5 minutes, the driver is dead or
        # wedged. Dump every thread's stack to the data dir (so the next boot can
        # tell us where), record it, and exit — the platform restarts us clean.
        # NOTHING between detecting the wedge and exiting may be able to raise.
        # The previous version put `anchor.record(...)` immediately before
        # `os._exit(1)` inside one try/except: when the anchor was the broken
        # thing — the exact case a watchdog exists for — the record raised, the
        # except swallowed it, and the restart was never reached. It failed
        # silently every 30 seconds for a week.
        #
        # AND the recovery must match the diagnosis. Making the exit unconditional
        # fixed the silent hang and introduced a restart loop: a full volume stops
        # turns completing, so the watchdog fired every five minutes forever, and
        # each restart killed the one console that could have said why. Restarting
        # cures a WEDGED PROCESS. It cannot cure a broken substrate, and a recovery
        # that cannot work is not worth the observability it destroys.
        stale = time.time() - _S.get("last_turn_ts", time.time())
        if stale > max(20 * TICK, 300) and not _restart_helps():
            # Futile: say so once, then leave `stale` intact so the Article IX.2
            # stall below still fires. Refusing to restart must never also mean
            # refusing to report — that would be the eight-day silence again.
            if "wd:futile" not in _S["notified"]:
                _S["notified"].add("wd:futile")
                print(f"[watchdog] driver wedged {stale:.0f}s — NOT restarting: a "
                      f"restart cannot fix this fault. Holding the console up so "
                      f"someone can see why.", file=sys.stderr, flush=True)
        elif stale > max(20 * TICK, 300):
            print(f"[watchdog] driver wedged {stale:.0f}s — restarting",
                  file=sys.stderr, flush=True)
            try:                                   # best-effort diagnostics only
                import faulthandler
                dump_path = os.path.join(os.path.dirname(anchor.EVENTS_PATH),
                                         "driver-wedge-stacks.txt")
                with open(dump_path, "w") as fh:
                    fh.write(f"driver wedged: no turn for {stale:.0f}s at "
                             f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC\n")
                    faulthandler.dump_traceback(file=fh)
            except Exception:
                pass
            try:                                   # best-effort record only
                anchor.record(_S["turn"], "error",
                              f"WATCHDOG: driver wedged {stale:.0f}s — restarting")
            except Exception:
                pass
            os._exit(1)                            # UNCONDITIONAL, and last

        # Article IX.2, completed: a world that is not RUNNING is stalled, not
        # merely unproductive. The failed-turn counter lives inside the turn, so
        # it can only count turns that happen — it reported 0 failed turns and no
        # stall through seven days of a dead world. This sees the ABSENCE.
        try:
            if stale > max(5 * TICK, 90) and not _S.get("goal_met"):
                _S["stall"] = (f"no turn has completed for {int(stale)}s — the world "
                               f"is not running (driver wedged or anchor unwritable)")
                if "stall:absence" not in _S["notified"]:
                    _S["notified"].add("stall:absence")
                    print(f"[stall] Article IX — {_S['stall']}", file=sys.stderr, flush=True)
                    try:
                        anchor.record(_S["turn"], "stall",
                                      f"STALL (Article IX) — {_S['stall']}")
                    except Exception:
                        _storage_fault("stall record")
        except Exception:
            pass

        # Nightly archive: history folded into dated, compressed files on the same
        # volume, so a reboot loses nothing AND the working set stops growing
        # forever. Runs on the first cycle after 02:00 UTC, once per day.
        try:
            g = time.gmtime()
            today = time.strftime("%Y-%m-%d", g)
            if g.tm_hour >= 2 and anchor.config_get("archived_day", "") != today:
                anchor.config_set("archived_day", today)   # claim it before the work
                rep = anchor.archive_night()
                _S["last_archive"] = rep
                print(f"[archive] {today}: " + ("ran — "
                      f"{rep['events_archived']:,} events, {rep['freed_mb']}MB freed"
                      if rep["ran"] else f"skipped — {rep['reason']}"),
                      file=sys.stderr, flush=True)
        except Exception:
            _storage_fault("nightly archive")

        # The gauge the data diet never gave us. Escalate BEFORE zero: at zero
        # every channel that could carry the warning is already broken.
        try:
            d = _disk()
            if d["used_pct"] < 75:                 # room again — the alarm re-arms
                _S["notified"] -= {"disk:80", "disk:95"}
            for mark in (95, 80):
                if d["used_pct"] >= mark and f"disk:{mark}" not in _S["notified"]:
                    _S["notified"].add(f"disk:{mark}")
                    warn = (f"data volume {d['used_pct']}% full "
                            f"({d['free_mb']}MB free of {d['total_mb']}MB) — at 100% the "
                            f"anchor stops accepting writes and the world stops governing")
                    print(f"[disk] {warn}", file=sys.stderr, flush=True)
                    try:
                        anchor.record(_S["turn"], "escalation", f"DISK — {warn}")
                        anchor.msg_send("chief", "Chief Governor", f"DISK: {warn}")
                    except Exception:
                        _storage_fault("disk escalation")
                    break
        except Exception:
            pass
        try:
            with _LOCK:
                views = G.units(_GRAPH, _CP, only=_live_ids())
                roster_by = {r["agent"]: r for r in economy.roster()}
                turn = _S["turn"]
            gen = anchor.generation()
            rows = []
            for u in views:
                r = roster_by.get(u.unit_id)
                if not r:
                    continue
                ratio = u.tokens / (r["budget"] or 1)
                eff = r["contribution"] / max(1, u.tokens / 1000)
                rows.append({"gen": gen, "uid": u.unit_id, "turn": turn,
                             "health": _agent_health(ratio, eff, u.status),
                             "utilisation": round(100 * min(1, ratio)),
                             "tokens": u.tokens, "contribution": r["contribution"],
                             "status": u.status})
            anchor.health_add_many(rows)
        except Exception:
            pass                                  # telemetry must never hurt the sim


def _offer_studio():
    """Now and then an agent with compute to spare is offered the studio, where it may
    build a web app of its own choice (gov/studio.py). It may say no."""
    import studio
    if not studio.ENABLED or _S["turn"] <= 0 or _S["turn"] % studio.EVERY_TURNS:
        return
    roster_by = {r["agent"]: r for r in economy.roster()}
    free = [u.unit_id for u in _by_uid().values()
            if not u.pending and (r := roster_by.get(u.unit_id)) and r["budget"]
            and u.tokens / r["budget"] < 0.6]
    who = studio.maybe_start(_S["turn"], free, studio.CONTEXT)
    if who:
        anchor.record(_S["turn"], "studio", f"{who} was offered the studio")


def _drive():
    while True:
        try:
            time.sleep(TICK)
            _S["driver_beat"] = time.time()       # the watchdog reads this pulse
            was_met = _S["goal_met"]
            with _LOCK:
                _one_turn()                       # fast game mechanics only
            # Slow work — DeepSeek calls — happens OUTSIDE the lock, so /api/*
            # requests never queue behind the model (that starvation caused the
            # BrokenPipe floods: pollers hung up before the lock freed).
            # Stewardship mode (IV.5): a met vision queues the DECISION with the
            # human — it does not stop the settlement, and chatter goes quiet to
            # save tokens while we hold.
            # Every model call below shares ONE time budget, and each part has its
            # own share of it: a slow model (a thinking build, a GPU shared with the
            # improvement cycle) costs the turn at most DRIVER_MODEL_BUDGET_S, then the
            # rule-based fallbacks decide. Without it one long reply outlived the
            # watchdog and the whole world restarted, hour after hour. The rarer,
            # weightier calls go first so chatter can never starve them.
            with brain.time_budget(DRIVER_MODEL_BUDGET_S):
                if SETTLEMENT and _S["turn"] > 0 and _S["turn"] % 25 == 0:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.4):
                        _governor_report()        # accountability upward: board scores it
                if SETTLEMENT and _S["turn"] % 6 == 0 and not _S["dev_proposal"] and not _S["goal_met"]:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.5):
                        _propose_development()
                # Skill memory: distill lessons when a vision completes, and
                # periodically during long runs — future generations read them.
                if not SETTLEMENT:
                    pass                          # the agency writes its own lessons
                elif _S["goal_met"] and not was_met:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.5):
                        _run_retrospective("vision-met")
                elif _S["turn"] > 0 and _S["turn"] % 30 == 0:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.5):
                        _run_retrospective("periodic")
                with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.4):
                    _fleet_speaks()
                with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.3):
                    _agency_turn()                # Phoenix 2.0: the content agency's client work
                if SETTLEMENT and not _S["goal_met"]:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.3):
                        _internal_voices()
                if SETTLEMENT and _S["turn"] % 5 == 0 and not _S["goal_met"]:
                    with brain.time_budget(DRIVER_MODEL_BUDGET_S * 0.3):
                        _peer_chatter()           # agents coordinating with each other
            try:
                _offer_studio()                   # own thread: the world never waits on a build
            except Exception as _e:               # noqa: BLE001 — the studio never fails a turn
                print(f"[studio] offer skipped: {type(_e).__name__}: {str(_e)[:80]}",
                      file=sys.stderr, flush=True)
        except Exception as e:                    # never let the loop die silently
            import traceback
            traceback.print_exc()
            # A turn that RAISED produced nothing, so Article IX must count it as
            # failed. It previously did not: the exception skipped the liveness
            # block entirely, so a world dying every tick reported failed_turns 0.
            _S["failed_turns"] = _S.get("failed_turns", 0) + 1
            _storage_fault(f"turn: {type(e).__name__}")
            # ...and DECLARE the stall here too. Article IX's stall block lives
            # further down _one_turn, past the point where these turns die, so a
            # world failing every tick would count 10, 100, 10,000 failed turns
            # and still report no stall. The declaration belongs wherever the
            # knowledge is, not only on the happy path.
            if _S["failed_turns"] >= 10 and not _S.get("goal_met"):
                _S["stall"] = (f"{_S['failed_turns']} consecutive turns raised "
                               f"{type(e).__name__}: {str(e)[:120]}")
                # The state stays live for the console; the LOG speaks once per
                # cause. An alarm that repeats every tick is one nobody reads.
                key = f"turnfail:{type(e).__name__}"
                if key not in _S["notified"] or _S["failed_turns"] % 200 == 0:
                    _S["notified"].add(key)
                    print(f"[stall] Article IX — {_S['stall']}",
                          file=sys.stderr, flush=True)
            try:
                anchor.record(_S["turn"], "error", str(e)[:300])
            except Exception:
                pass                              # even a broken anchor can't kill the loop


_SNAP_CACHE = {"ts": 0.0, "data": None}
_SNAP_LOCK = threading.Lock()


def _snapshot() -> dict:
    # One computation serves every viewer for a second — N pollers used to mean N
    # full snapshots per second, which is how popularity became an outage. Stale-
    # while-revalidate: exactly one request rebuilds; everyone else gets the last
    # snapshot instantly.
    now = time.time()
    if _SNAP_CACHE["data"] is not None and now - _SNAP_CACHE["ts"] < 1.0:
        return _SNAP_CACHE["data"]
    if not _SNAP_LOCK.acquire(blocking=False):
        if _SNAP_CACHE["data"] is not None:
            return _SNAP_CACHE["data"]
        _SNAP_LOCK.acquire()                       # first-ever build: wait for it
        try:
            return _SNAP_CACHE["data"] or {}
        finally:
            _SNAP_LOCK.release()
    try:
        return _snapshot_build(now)
    finally:
        _SNAP_LOCK.release()


def _snapshot_build(now: float) -> dict:
    with _LOCK:
        views = G.units(_GRAPH, _CP, only=_live_ids())
        sc = V.scorecard(sim.world(), sim.structures(), _S["side_effects"], _vision())
        roster_by = {r["agent"]: r for r in economy.roster()}
        # spend = the LIVING fleet's outstanding compute (what the cap governs);
        # lifetime burn — every token ever spent, across restarts — is tracked apart
        active_spent = sum(u.tokens for u in views if u.unit_id in roster_by)
        spend_ratio = active_spent / G.TOKEN_CAP if G.TOKEN_CAP else 1.0
        proposal = board.propose_vision(sc, spend_ratio, _S["vision_key"])
        agents = []
        for u in views:
            r = roster_by.get(u.unit_id)
            if not r:
                continue                                  # only enlisted agents
            budget = r["budget"] or 1
            ratio = u.tokens / budget
            born = _S["born"].get(u.unit_id, _S["turn"])
            age_turns = max(1, _S["turn"] - born + 1)
            burn = u.tokens // age_turns                  # compute per turn
            eff = r["contribution"] / max(1, u.tokens / 1000)
            agents.append({
                "uid": u.unit_id, "role": r["role"], "tier": r["tier"],
                "task": u.task, "node": u.node, "status": u.status,
                "tokens": u.tokens, "budget": r["budget"], "contribution": r["contribution"],
                "health": _agent_health(ratio, eff, u.status),
                "overwork": ratio > 0.8, "pending": bool(u.pending),
                "order": _S["orders"].get(u.unit_id),
                # token math / compute utilisation, per agent
                "age_turns": age_turns,
                "burn_per_turn": burn,
                "utilisation_pct": round(100 * min(1, ratio)),
                "efficiency": round(eff, 2),
                "eta_turns": (max(0, budget - u.tokens) // burn) if burn else None,
            })
        errors_recent = sum(1 for e in anchor.event_log(300) if "[error]" in e)
        # A unit parked at an irreversible gate is waiting on the HUMAN — if nobody
        # notices, the whole world stalls (a herald can sit for hundreds of turns).
        # Surface it loudly instead of letting it drown in the log.
        gate_unit = next((u for u in views
                          if u.pending and u.pending.get("reversible") is False), None)
        human_gate = None
        if gate_unit:
            waited = _S["turn"] - _S.get("gate_since", _S["turn"])
            cost = _S.get("last_spoil_loss", 0)
            human_gate = (f"{gate_unit.unit_id}: {gate_unit.pending.get('action', '')} — "
                          f"waiting {waited} turns"
                          + (f", costing ~{cost:,} food/turn in rot" if cost else ""))
            if _S.get("gate_since_ts"):
                left = max(0, TACIT_CONSENT_S - (time.time() - _S["gate_since_ts"]))
                human_gate += f" · tacit consent in {int(left // 60)}m (IV.7)"
        persistent = bool(os.environ.get("GOV_DATA_DIR", "")) and \
            sim.DB.startswith(os.environ.get("GOV_DATA_DIR", "\x00"))
        # The settlement's balance sheet — assets on one side, upkeep and burn on the
        # other. Deferred maintenance and a waiting human gate are LIABILITIES.
        w0 = sim.world()
        conds = sim.conditions()
        fixed = disrepair = 0
        for dv in sim.dev_catalog():
            if dv["built"]:
                v = sum(dv["cost"].values()) * dv["built"]
                fixed += v
                disrepair += round(v * (100 - conds.get(dv["name"], 100)) / 100)
        current_total = sum(w0[r] for r in sim.RESOURCES)
        balance = {
            "current_assets": {r: w0[r] for r in sim.RESOURCES},
            "current_total": current_total,
            "fixed_assets": fixed,
            "conditions": conds,
            "disrepair_liability": disrepair,
            "food_cap": sim.food_cap(w0),
            "intangibles": {"lessons": anchor.skills_count(),
                            "external_facts": anchor.external_count()},
            "outstanding_compute": active_spent,
            "waiting_on_human": human_gate,
            "net_worth": current_total + fixed - disrepair,
        }
        system = {
            "uptime_s": round(time.time() - START_TS),
            "last_turn_age_s": round(time.time() - _S["last_turn_ts"], 1),
            # a live brain stretches turns (model chatter runs between them) — the
            # stalled-driver alarm allows for that latency before crying wolf
            "driver_ok": (time.time() - _S["last_turn_ts"]) < max(5 * TICK, 90) or _S["goal_met"],
            "brain": brain.brain_name(),
            "fleet": len(agents),
            "avg_health": round(sum(a["health"] for a in agents) / len(agents)) if agents else 0,
            "fleet_burn_per_turn": sum(a["burn_per_turn"] for a in agents),
            "spend_pct": round(100 * active_spent / G.TOKEN_CAP) if G.TOKEN_CAP else 100,
            "lifetime_burn": anchor.counter_get("lifetime_spend") + active_spent,
            # value per compute: what the living fleet has produced per 1k tokens —
            # THE number for "are we getting value for scarce compute"
            "value_per_1k": round(sum(a["contribution"] for a in agents)
                                  / max(1, active_spent / 1000), 2),
            "birth_throttle": (anchor.config_get("birth_throttle", "1")
                               if _S["turn"] < anchor.counter_get("throttle_until") else "1"),
            "errors_recent": errors_recent,
            "storage": "volume (persistent)" if persistent else "ephemeral (resets on redeploy)",
            # the anchor (skills, reasoning, chats, knowledge) lives in its own DB and
            # is never deleted — not even by a world reset
            "memory": "permanent (own DB, survives world resets)",
            "human_gate": human_gate,
            "stall": _S.get("stall"),
            "failed_turns": _S.get("failed_turns", 0),
            # Busy is not the same as productive, and the console must not let one
            # stand in for the other (Article I.2).
            "waste_turns": _S.get("waste_turns", 0),
            "tick_s": TICK,
            # Read from memory and the filesystem, never from the anchor — these
            # two have to stay readable precisely when the anchor does not.
            "disk": _disk(),
            "storage_faults": _STORAGE["faults"],
            "storage_last_fault": _STORAGE["last"],
            "last_archive": _S.get("last_archive"),
            "archives": anchor.archives()[:8],
        }
        out = {
            "vision": {"name": _vision().name, **sc},
            "strategy": {
                "current_key": _S["vision_key"], "current": _vision().name,
                "options": [{"key": k, "name": v.name} for k, v in V.VISIONS.items()],
                "proposal": proposal,
            },
            "world": sim.world(),
            "structures": sim.structures(),
            "map": sim.map_state(),
            "buildable": list(sim.STRUCTURES.keys()),
            "dev_catalog": sim.dev_catalog(),
            "dev_total_built": sum(d["built"] for d in sim.dev_catalog()),
            "dev_proposal": _S["dev_proposal"],
            "units": [asdict(u) for u in views],
            "balance": balance,
            "spent": active_spent, "cap": G.TOKEN_CAP,
            "events": anchor.event_log(300),
            "event_count": anchor.event_count(),
            "knowledge": anchor.summary(),
            "roster": economy.roster(),
            "agents": agents,
            "external": anchor.external(12),
            "external_count": anchor.external_count(),
            "skills": anchor.skills_top(5),
            "skills_count": anchor.skills_count(),
            "system": system,
            "brain": brain.brain_name(),
            "board": {"governors": list(board.GOVERNORS), "quorum": board.QUORUM,
                      "last": _S["last_vote"]},
            "cap_proposal": board.propose_cap(spend_ratio, sc, G.TOKEN_CAP),
            "resources": list(sim.RESOURCES),
            "turn": _S["turn"], "goal_met": _S["goal_met"],
        }
    _SNAP_CACHE["data"], _SNAP_CACHE["ts"] = out, now
    return out


def _constitution_text() -> str:
    # One reader (anchor.charter_text), so the text shown on /rules and the version
    # stamped onto every decision can never describe different rules (Article X.1).
    return anchor.charter_text() or "# The Constitution\n\n(CONSTITUTION.md not found next to the app.)"


def _rules_data() -> dict:
    return {
        "charter": anchor.charter(),          # X: which rules these are, and whether
                                              # the label still matches the text
        "resources": {r: sim.BASE[r] for r in sim.RESOURCES},
        "structures": {k: {"cost": v["cost"], "effect": v["effect"]}
                       for k, v in sim.STRUCTURES.items()},
        "quota": sim.QUOTA, "ages": V.AGES,
        # exponential era pricing: each advance costs 100x the previous one
        "advance_cost": sim.ADVANCE_COST,
        "advance_costs": {age: sim.advance_cost(age) for age in sim.AGE_ORDER[:-1]},
        "age_ladder": sim.age_ladder(),
        "difficulty": sim.difficulty(),
        "advance_growth": sim.ADVANCE_GROWTH,
        "tiers": [{"name": x["name"], "budget": x["budget"], "promote_at": x["promote_at"],
                   "can": list(x["can"])} for x in economy.TIERS],
        "board": {"governors": list(board.GOVERNORS), "quorum": board.QUORUM},
        "visions": {k: {"name": v.name, "target_age": v.target_age,
                        "target_buildings": v.target_buildings,
                        "target_resources": v.target_resources,
                        "max_side_effects": v.max_side_effects} for k, v in V.VISIONS.items()},
        "cap": G.TOKEN_CAP, "idle_after_s": G.IDLE_AFTER_S,
        "constitution": _constitution_text(),
    }


class QuietServer(ThreadingHTTPServer):
    """A ThreadingHTTPServer that doesn't spam tracebacks when a poller hangs up."""
    def handle_error(self, request, client_address):
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def _mechanic_web():
    """The Software Mechanic mounts here. It owns its pages and its API (mechanic/web.py);
    the console lends it the process, the port, the palette and the token gate."""
    import sys as _sys
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in _sys.path:
        _sys.path.insert(0, root)
    from mechanic import web
    if os.environ.get("MECHANIC_WATCH", "1") != "0":
        web.start_watch()                      # idempotent; the watch loop lives here
    return web


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json", download=None, headers=None):
        payload = body.encode() if isinstance(body, str) else body
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if download:                          # serve as a file download
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass                                  # client hung up mid-response — not an error

    # An agent's app runs in a browser sandbox of its own: the CSP `sandbox` directive
    # gives it an opaque origin (no console cookies, no same-origin /api calls) and
    # default-src/connect-src 'none' stop every load and every call. studio.check()
    # refuses network code before this, but this header is what makes it impossible.
    _APP_CSP = ("sandbox allow-scripts allow-forms allow-modals; default-src 'none'; "
                "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
                "font-src data:; media-src data: blob:; connect-src 'none'; form-action 'none'; "
                "base-uri 'none'; frame-ancestors 'self'")

    def _serve_app(self, path: str):
        import studio
        m = re.match(r"^/apps/(\d+)/?(?:index\.html)?$", path.split("?", 1)[0])
        html = studio.app_html(int(m.group(1))) if m else None
        if html is None:
            return self._send(404, json.dumps({"error": "no such app"}))
        try:
            studio.record_use(int(m.group(1)), "view", self._visitor())   # the value matrix
        except Exception:                         # noqa: BLE001 — counting never blocks serving
            pass
        payload = html.encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Security-Policy", self._APP_CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    _PAGE_TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript",
                   ".css": "text/css", ".png": "image/png", ".jpg": "image/jpeg",
                   ".glb": "model/gltf-binary", ".json": "application/json"}
    _PAGE_CACHE: dict = {}

    def _serve_page_file(self, rel: str):
        """Serve a file from gov/pages/ — the 3D worlds and their vendored engines.
        The path is resolved and must stay inside the pages dir (no traversal), and
        files are cached in memory after the first read (they never change at runtime)."""
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pages")
        full = os.path.realpath(os.path.join(base, rel.lstrip("/")))
        if not full.startswith(os.path.realpath(base) + os.sep):
            return self._send(404, json.dumps({"error": "not found"}))
        if full not in self._PAGE_CACHE or os.environ.get("PHOENIX_DEV"):   # dev: always re-read
            try:
                with open(full, "rb") as f:
                    self._PAGE_CACHE[full] = f.read()
            except OSError:
                return self._send(404, json.dumps({"error": "not found"}))
        ctype = self._PAGE_TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
        body = self._PAGE_CACHE[full]
        if b"<!--NAV-->" in body:                 # the 3D worlds wear the same navigation
            body = body.replace(b"<!--NAV-->", ("<style>" + NAV_CSS + ".gnav{position:fixed;top:0;left:0;right:0;"
                                                "z-index:30;background:rgba(255,255,255,0.88)}</style>" + NAV).encode())
        elif (full.endswith(".js") and len(body) > 4096
              and "gzip" in self.headers.get("Accept-Encoding", "")):
            # The vendored engines are megabytes of text; gzip cuts them ~5x for phones
            # on slow links. Compressed once, then kept with the file.
            gz = self._PAGE_CACHE.get(full + ".gz")
            if gz is None or os.environ.get("PHOENIX_DEV"):
                import gzip
                gz = self._PAGE_CACHE[full + ".gz"] = gzip.compress(body, 6)
            return self._send(200, gz, ctype, headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return self._send(200, body, ctype)

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}") if n else {}
        except json.JSONDecodeError:
            return {}

    def log_message(self, *_):
        pass

    # ── analytics: who is watching, PERMANENTLY recorded (anchor.visitors) ───
    _TOUCHED: dict = {}                           # visitor hash → last DB write ts
    _CHAT_LAST: dict = {}                         # visitor hash → last chat ts
    _MODEL_TEST = {"lock": threading.Lock(), "last": 0.0}   # one model test at a time, spaced

    def _visitor(self) -> str:
        """Identify the visitor (hash of ip+ua, nothing stored beyond that) and
        record presence in the permanent anchor — throttled to one DB write per
        30s per visitor so 1-second pollers don't hammer SQLite."""
        import hashlib
        ip = (self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
              or self.client_address[0])
        ua = self.headers.get("User-Agent", "")
        h = hashlib.sha1(f"{ip}|{ua}".encode()).hexdigest()[:12]
        now = time.time()
        if now - Handler._TOUCHED.get(h, 0) > 30:
            Handler._TOUCHED[h] = now
            try:
                if anchor.visitor_touch(h):
                    anchor.metric_bump("visitors")   # daily series, from the same truth
            except Exception:
                pass
        return h

    def _count_view(self):
        # Belt and braces: nothing about counting a view may stand between a
        # reader and the page. Telemetry is the least important write here and
        # must never be the reason a request goes unanswered.
        try:
            self._visitor()
            anchor.metric_bump("pageviews")
        except Exception:
            pass

    # ── /admin: the operator's view of everything ────────────────────────────
    def _admin_token_ok(self) -> bool:
        """ADMIN_TOKEN guards what must never be public: the full reset, and the
        whole-world export. It is separate from CONSOLE_TOKEN and has no open default."""
        import hmac
        want = os.environ.get("ADMIN_TOKEN", "").strip()
        return bool(want) and hmac.compare_digest(self.headers.get("X-Admin-Token", "").strip(), want)

    def _reset_secret_ok(self) -> tuple[bool, str]:
        """The full reset is never open to the public. It needs ADMIN_TOKEN when that is
        set, otherwise CONSOLE_TOKEN; with neither set it is disabled. Either header may
        carry it. Returns (allowed, reason)."""
        import hmac
        secret = (os.environ.get("ADMIN_TOKEN", "").strip() or os.environ.get("CONSOLE_TOKEN", "").strip())
        if not secret:
            return False, "disabled"
        got = [self.headers.get(h, "").strip() for h in ("X-Admin-Token", "X-Console-Token")]
        return any(g and hmac.compare_digest(g, secret) for g in got), "token"

    def _send_file(self, path: str, ctype: str, download: str):
        """Stream a file in chunks — a whole-world export never has to fit in memory."""
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.end_headers()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _admin_get(self):
        import admin
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        q = parse_qs(u.query)
        what = u.path.rsplit("/", 1)[1]
        if what == "systems":
            live = {"turn": _S["turn"], "agents": len(_S["villagers"]), "goal_met": _S["goal_met"]}
            return self._send(200, json.dumps(admin.systems(live), default=str))
        if what == "compute":
            try:
                hours = max(1, min(24 * 90, int(q.get("hours", ["48"])[0])))
            except ValueError:
                hours = 48
            return self._send(200, json.dumps(admin.compute(hours), default=str))
        if what == "actors":
            return self._send(200, json.dumps(admin.actors(), default=str))
        if what == "journal":
            return self._send(200, json.dumps(admin.journal(), default=str))
        if what == "journal.md":
            return self._send(200, admin.journal_markdown(), "text/markdown; charset=utf-8",
                              download="phoenix-innovation-journal.md")
        if what == "export.json":
            if os.environ.get("ADMIN_TOKEN", "").strip() and not self._admin_token_ok():
                return self._send(401, json.dumps({"error": "admin token required for the whole-world export"}))
            d = os.path.join(anchor._DATA_DIR, "exports")
            os.makedirs(d, exist_ok=True)
            path = os.path.join(d, f"download-{os.getpid()}-{threading.get_ident()}.json")
            try:
                admin.export_all(path)
                self._send_file(path, "application/json",
                                time.strftime("phoenix-world-%Y%m%d-%H%M%S.json", time.gmtime()))
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            return None
        return self._send(404, json.dumps({"error": "no such admin view"}))

    def _admin_post(self):
        import admin
        body = self._read_json()
        what = self.path.rsplit("/", 1)[1]
        if what == "efficiency":
            return self._send(200, json.dumps(admin.efficiency_review(), default=str))
        if what == "note":
            text = str(body.get("text") or "").strip()
            if not text:
                return self._send(400, json.dumps({"error": "text required"}))
            jid = admin.note("note", "operator", text.split("\n")[0][:120], text)
            anchor.record(_S["turn"], "operator", f"journal note J{jid}: {text[:120]}")
            return self._send(200, json.dumps({"ok": True, "journal_id": jid}))
        if what == "full-reset":
            ok, why = self._reset_secret_ok()
            if why == "disabled":
                return self._send(403, json.dumps({"error": "full reset is disabled: set ADMIN_TOKEN (or CONSOLE_TOKEN) on the server"}))
            if not ok:
                return self._send(401, json.dumps({"error": "admin token required",
                                                   "needs": "admin" if os.environ.get("ADMIN_TOKEN", "").strip() else "console"}))
            if str(body.get("confirm", "")).strip() != "RESET EVERYTHING":
                return self._send(400, json.dumps({"error": "confirm with the words RESET EVERYTHING"}))
            anchor.record(_S["turn"], "operator", "FULL RESET ordered — exporting the whole world, then "
                                                  "deleting every database and the event log")
            with _LOCK:                            # the director stops writing while we export
                out = admin.full_reset()

            def _restart():
                time.sleep(0.7)                   # let the response flush first
                os._exit(1)                        # the supervisor starts a world from nothing
            threading.Thread(target=_restart, daemon=True).start()
            return self._send(200, json.dumps({"ok": True, "restarting": True, **out}))
        return self._send(404, json.dumps({"error": "no such admin action"}))

    def do_GET(self):
        if self.path == "/healthz":
            # The host's health check: process up, record writable, commit, uptime.
            import improve as _imp
            try:
                anchor.config_get("healthz")
                writable = os.access(anchor._DATA_DIR, os.W_OK)
            except Exception:                     # noqa: BLE001 — a probe reports
                writable = False
            return self._send(200 if writable else 503, json.dumps({
                "ok": writable, "commit": (os.environ.get("PHOENIX_COMMIT") or
                                           os.environ.get("SOURCE_COMMIT", ""))[:12],
                "uptime_s": int(time.time() - _BOOT_TS), "data_dir": anchor._DATA_DIR,
                "brain": brain.brain_name(), "improve": _imp.enabled(),
                "isolation": _imp.workspace.sandbox_mode()}))
        if self.path in ("/", "/index.html"):
            self._count_view()
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if self.path == "/agents":
            self._count_view()
            return self._send(200, AGENTS_PAGE, "text/html; charset=utf-8")
        if self.path == "/chats":
            self._count_view()
            return self._send(200, CHATS_PAGE, "text/html; charset=utf-8")
        if self.path == "/rules":
            self._count_view()
            return self._send(200, RULES_PAGE, "text/html; charset=utf-8")
        if self.path == "/logs":
            self._count_view()
            return self._send(200, LOGS_PAGE, "text/html; charset=utf-8")
        if self.path == "/skills":
            self._count_view()
            return self._send(200, SKILLS_PAGE, "text/html; charset=utf-8")
        if self.path == "/leaderboard":
            self._count_view()
            return self._send(200, LEADERBOARD_PAGE, "text/html; charset=utf-8")
        if self.path == "/work":
            self._count_view()
            return self._send(200, WORK_PAGE, "text/html; charset=utf-8")
        if self.path == "/apps":
            self._count_view()
            return self._send(200, APPS_PAGE, "text/html; charset=utf-8")
        if self.path == "/api/apps":
            import studio
            studio.init_once()
            return self._send(200, json.dumps({"apps": studio.apps(60), "studio": studio.summary()}))
        if self.path.startswith("/apps/"):
            return self._serve_app(self.path)
        if self.path == "/flow":
            self._count_view()
            return self._send(200, FLOW_PAGE, "text/html; charset=utf-8")
        if self.path == "/network":
            self._count_view()
            return self._send(200, NETWORK_PAGE, "text/html; charset=utf-8")
        if self.path == "/comms":
            self._count_view()
            return self._send(200, COMMS_PAGE, "text/html; charset=utf-8")
        if self.path == "/models":
            self._count_view()
            return self._send(200, MODELS_PAGE, "text/html; charset=utf-8")
        if self.path == "/improve":
            self._count_view()
            return self._send(200, IMPROVE_PAGE, "text/html; charset=utf-8")
        if self.path == "/admin":
            self._count_view()
            return self._send(200, ADMIN_PAGE, "text/html; charset=utf-8")
        if self.path.startswith("/api/admin/"):
            return self._admin_get()
        if self.path == "/utopia":
            self._count_view()
            return self._send(200, UTOPIA_PAGE, "text/html; charset=utf-8")
        if self.path == "/api/utopia":
            import utopia
            works = [dict(d, effect=sim._custom_effect_text(d), condition=sim.conditions().get(d["name"], 100))
                     for d in sim.custom_devs() if d["kind"] == "utopia"]
            w = sim.world()
            return self._send(200, json.dumps({
                "state": sim.utopia_state(), "works": works, "budget": utopia.budget(),
                "age": sim.canonical_age(w["age"]), "pending": _S.get("dev_proposal"),
                "shapes": list(sim.UTOPIA_SHAPES), "qualities": list(sim.UTOPIA_QUALITIES)}, default=str))
        if self.path == "/research":
            self._count_view()
            return self._send(200, RESEARCH_PAGE, "text/html; charset=utf-8")
        if self.path == "/research.md":
            import research
            return self._send(200, research.render(), "text/markdown; charset=utf-8")
        if self.path == "/api/research":
            import research
            return self._send(200, json.dumps({"chain": research.verify_chain(),
                                               "entries": research.entries(limit=500)}))
        if self.path == "/api/improve":
            import improve
            return self._send(200, json.dumps({"status": improve.status(), "cycles": improve.cycles(),
                                               "proposals": improve.proposals()}))
        if self.path.startswith("/api/improve/") and self.path.endswith(".patch"):
            import improve
            try:
                p = improve.proposal(int(self.path.rsplit("/", 1)[1][:-6]))
            except ValueError:
                p = None
            if not p:
                return self._send(404, json.dumps({"error": "no such proposal"}))
            return self._send(200, p["patch"] or "", "text/x-diff; charset=utf-8")
        if self.path.startswith("/api/models"):
            import models_page
            import netretry
            from urllib.parse import parse_qs, urlparse
            w = (parse_qs(urlparse(self.path).query).get("window") or ["24h"])[0]
            d = models_page.review(w)
            p = brain.provider()
            d["provider"] = ({"configured": True, "model": p["model"], "kind": p["kind"],
                              "host": brain._host(p), "native": dict(brain.NATIVE)}
                             if p else {"configured": False})
            d["provider"].update(stats=dict(netretry.STATS), breakers=netretry.breakers(),
                                 policy={"retries": netretry.RETRIES, "backoff_s": netretry.BACKOFF_S,
                                         "break_after": netretry.BREAK_AFTER, "cool_s": netretry.COOL_S})
            d["gateway"] = brain.gateway_status(p) if p else {"error": "no model configured"}
            d["test_targets"] = brain.test_targets()
            return self._send(200, json.dumps(d))
        if self.path == "/map":
            self._count_view()
            return self._send(200, MAP_PAGE, "text/html; charset=utf-8")
        # The 3D worlds live as standalone files under gov/pages/ (each is a whole
        # scene — far too large to inline), with their engines VENDORED under
        # gov/pages/vendor/ so the deployed console needs no CDN and no network.
        _route = self.path.split("?", 1)[0]       # a page takes options in its query (?q=low&tod=0.5)
        if _route == "/map3d":
            self._count_view()
            return self._serve_page_file("map3d.html")
        if _route == "/babylon":
            self._count_view()
            return self._serve_page_file("babylon.html")
        if _route.startswith("/pages/"):
            return self._serve_page_file(_route[len("/pages/"):])
        if _route in ("/v2", "/v2/"):              # Phoenix 2.0: the work board; the 3D views on ?view=
            self._count_view()
            _q = self.path.split("?", 1)[1] if "?" in self.path else ""
            return self._serve_page_file("v2/index.html" if "view=" in _q else "v2/board.html")
        if _route == "/api/v2/office":
            self._visitor()
            return self._send(200, json.dumps(office.payload(_snapshot(), office.feed(
                _lingo(anchor.msg_thread("internal", 80)), _lingo(anchor.msg_thread("chief", 20)),
                _lingo(anchor.msg_thread("all", 20)), anchor.comm_recent(80)),
                decisions=anchor.reasons_top(40), lessons=anchor.skills_top(12),
                lessons_count=anchor.skills_count(), careers=anchor.careers(40),
                tiers=economy.TIERS, workshop=_workshop(), language=_lingo_summary(),
                jobs=_jobs(), agency=_agency_view())))
        if _route == "/api/v2/clients":           # your own clients: private, owner only
            ok, why = self._reset_secret_ok()
            if not ok:
                return self._send(403 if why == "disabled" else 401, json.dumps(_CLIENTS_LOCKED[why]))
            ag = _agency()
            if not ag:
                return self._send(404, json.dumps({"error": "the agency is off (AGENCY=0)"}))
            return self._send(200, json.dumps({"briefs": ag.mine(), "samples": ag.samples_on(),
                                               "stats": ag.stats()}))
        if self.path == "/api/workdata":
            import workspace as WS
            WS.init()
            wtasks = WS.sync_tasks()              # sync first so counts are current
            return self._send(200, json.dumps({
                "world": WS.world(),
                "tasks": wtasks,
                "module": WS.read_file("calculator.py"),
                "brain": brain.brain_name(),
                "recent": [e for e in anchor.event_log(200)
                           if "[work]" in e or "[waste]" in e][:12],
            }))
        if self.path == "/api/flowdata":
            # The governed-decision pipeline, counted from the permanent record.
            snap = _snapshot()
            return self._send(200, json.dumps({
                "stats": anchor.flow_stats(),
                "authorities": anchor.decision_authorities(),
                "actors": anchor.decision_actors(8),
                "series": anchor.decision_series(28),
                "lag": anchor.decision_lag(),
                "board_record": anchor.board_record(),
                "journeys": anchor.reasons_top(24),
                "board": {"governors": list(board.GOVERNORS), "quorum": board.QUORUM},
                "gate": snap.get("system", {}).get("human_gate"),
                "stall": snap.get("system", {}).get("stall"),
                "tacit_after_s": TACIT_CONSENT_S,
                "turn": _S["turn"],
                "brain": brain.brain_name(),
            }))
        if self.path == "/api/netdata":
            # The communication graph: agents, the edges between them, and which
            # of those edges actually changed behaviour.
            with _LOCK:
                views = G.units(_GRAPH, _CP, only=_live_ids())
            live = {u.unit_id: u for u in views}
            nodes = []
            for r in economy.roster(alive_only=False)[:40]:
                u = live.get(r["agent"])
                nodes.append({"id": r["agent"], "role": r["role"], "tier": r["tier"],
                              "contribution": r["contribution"], "alive": r["alive"],
                              "tokens": u.tokens if u else 0,
                              "status": u.status if u else "retired"})
            edges = anchor.comm_edges(4000)
            # The Governor and the Board speak but hold no roster seat. Without a
            # node they'd be silently dropped and their edges would vanish — an
            # honest graph shows every participant, not just the paid ones.
            known = {n["id"] for n in nodes}
            for who in [e["from"] for e in edges] + [e["to"] for e in edges]:
                if who not in known:
                    known.add(who)
                    nodes.append({"id": who, "role": "office", "tier": 3,
                                  "contribution": 0, "alive": True,
                                  "tokens": 0, "status": "standing office"})
            return self._send(200, json.dumps({
                "nodes": nodes,
                "edges": edges,
                "recent": _lingo_decorate(anchor.comm_recent(40)),
                "totals": anchor.comm_totals(),
                "series": anchor.comm_series(24),
                "activity": anchor.comm_activity(60),
                "turn": _S["turn"],
                "brain": brain.brain_name(),
            }))
        if self.path.startswith("/api/lang/"):
            import lingo
            from urllib.parse import parse_qs, urlparse
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/api/lang/dictionary":
                return self._send(200, json.dumps({"words": lingo.dictionary(q.get("q", "")[:80])}))
            if u.path == "/api/lang/translate":
                if q.get("id", "").isdigit():
                    t = lingo.translate(int(q["id"]))
                    return self._send(200 if t else 404, json.dumps(t or {"error": "no such message"}))
                return self._send(200, json.dumps(lingo.translate_text(q.get("text", "")[:2000])))
            return self._send(404, json.dumps({"error": "not found"}))
        if self.path == "/language":
            self._count_view()
            return self._send(200, LANGUAGE_PAGE, "text/html; charset=utf-8")
        if self.path == "/api/lang":
            import lingo                              # the agents' own language, measured
            return self._send(200, json.dumps(lingo.summary()))
        if self.path == "/api/commsdata":
            return self._send(200, json.dumps({
                "conversations": anchor.conversations(60),
                "stats": anchor.conv_stats(),
                "enabled": anchor._CONV_COLS,   # VII.4: report the feature we ACTUALLY have
                "turn": _S["turn"],
            }))
        if self.path.startswith("/api/conversation"):
            from urllib.parse import parse_qs, urlparse
            conv = (parse_qs(urlparse(self.path).query).get("c") or [""])[0]
            if not conv:
                return self._send(400, json.dumps({"error": "conversation id required"}))
            return self._send(200, json.dumps({"conv": conv,
                                               "turns": anchor.conversation(conv)}))
        if self.path == "/api/evaldata":
            return self._send(200, json.dumps({
                "runs": anchor.eval_runs(50),
                "model_calls": anchor.model_calls_stats(),
                "prompt_overruns": brain.prompt_overruns(),   # III.5: the ceiling's bite
                "brain": brain.brain_name(),
            }))
        if self.path == "/api/skillsdata":
            return self._send(200, json.dumps({
                "skills": anchor.skills_top(50),
                "skills_count": anchor.skills_count(),
                "reasons": anchor.reasons_top(120),
                "reasons_count": anchor.reasons_count(),
                "tiers": [{"name": x["name"], "budget": x["budget"],
                           "promote_at": x["promote_at"], "can": list(x["can"])}
                          for x in economy.TIERS],
                "brain": brain.brain_name(),
            }))
        if self.path.startswith("/api/lineage"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                did = int(q.get("id", ["0"])[0])
            except ValueError:
                did = 0
            return self._send(200, json.dumps(anchor.lineage(did)))
        if self.path.startswith("/api/careers/export"):
            # The Hall of Records as a file: every agent's full life, oldest first.
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            fmt = (q.get("format", ["csv"])[0] or "csv").lower()
            rows = anchor.careers_rows()

            def _iso(ts):
                return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)) if ts else ""
            if fmt == "jsonl":
                body = "\n".join(json.dumps({"gen": g, "uid": u, "turn": t, "ts": ts,
                                             "event": ev, "detail": de})
                                 for g, u, t, ts, ev, de in rows) + ("\n" if rows else "")
                mime = "application/x-ndjson"
            else:
                import csv as _csv
                import io as _io
                buf = _io.StringIO()
                wcsv = _csv.writer(buf)
                wcsv.writerow(["gen", "uid", "turn", "utc_time", "event", "detail"])
                for g, u, t, ts, ev, de in rows:
                    wcsv.writerow([g, u, t, _iso(ts), ev, de])
                body, mime, fmt = buf.getvalue(), "text/csv", "csv"
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            return self._send(200, body, mime, download=f"phoenix-careers-{stamp}.{fmt}")
        if self.path.startswith("/api/health/export"):
            # Per-agent (or full) health telemetry — the permanent 5-second vitals log.
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            uid = (q.get("uid", [""])[0] or "").strip()
            gen_s = (q.get("gen", [""])[0] or "").strip()
            gen = int(gen_s) if gen_s.isdigit() else None
            fmt = (q.get("format", ["csv"])[0] or "csv").lower()
            rows = anchor.health_rows(gen, uid)

            def _iso(ts):
                return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts)) if ts else ""
            if fmt == "jsonl":
                body = "\n".join(json.dumps({"gen": g, "uid": u, "turn": t, "ts": ts,
                                             "health": h, "utilisation": ut, "tokens": tk,
                                             "contribution": ct, "status": st})
                                 for g, u, t, ts, h, ut, tk, ct, st in rows) + ("\n" if rows else "")
                mime = "application/x-ndjson"
            else:
                import csv as _csv
                import io as _io
                buf = _io.StringIO()
                wcsv = _csv.writer(buf)
                wcsv.writerow(["gen", "uid", "turn", "utc_time", "health_pct",
                               "utilisation_pct", "tokens", "contribution", "status"])
                for g, u, t, ts, h, ut, tk, ct, st in rows:
                    wcsv.writerow([g, u, t, _iso(ts), h, ut, tk, ct, st])
                body, mime, fmt = buf.getvalue(), "text/csv", "csv"
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            name = f"phoenix-health-{uid or 'all'}-{stamp}.{fmt}"
            return self._send(200, body, mime, download=name)
        if self.path == "/api/careers":
            ev_total, agents_ever = anchor.careers_count()
            hs = anchor.health_summaries()
            careers = anchor.careers(40)
            for cr in careers:                    # vitals digest joins the career record
                cr["health"] = hs.get((cr["gen"], cr["uid"]))
            return self._send(200, json.dumps({
                "careers": careers,
                "events_total": ev_total,
                "agents_ever": agents_ever,
                "generation": anchor.generation(),
            }))
        if self.path.startswith("/api/logs/export"):
            # Export the PERMANENT log as a downloadable file, filtered by kind,
            # free text, and a UTC time window. Formats: txt (as displayed),
            # jsonl (raw permanent records), csv.
            from urllib.parse import urlparse, parse_qs
            from datetime import datetime, timezone
            q = parse_qs(urlparse(self.path).query)
            kind_f = (q.get("kind", [""])[0] or "").strip()
            text_f = (q.get("q", [""])[0] or "").strip().lower()
            fmt = (q.get("format", ["txt"])[0] or "txt").lower()
            if fmt not in ("txt", "jsonl", "csv"):
                fmt = "txt"

            def _parse_ts(key):
                v = (q.get(key, [""])[0] or "").strip()
                if not v:
                    return None
                try:      # datetime-local value, interpreted as UTC
                    return datetime.fromisoformat(v).replace(tzinfo=timezone.utc).timestamp()
                except ValueError:
                    return None
            since, until = _parse_ts("since"), _parse_ts("until")

            rows = []
            try:
                with open(anchor.EVENTS_PATH) as f:
                    for ln in f:
                        try:
                            d = json.loads(ln)
                        except json.JSONDecodeError:
                            continue
                        if kind_f and d.get("kind") != kind_f:
                            continue
                        if text_f and text_f not in \
                                f"[{d.get('kind', '')}] {d.get('note', '')}".lower():
                            continue
                        ts = d.get("ts")
                        if since is not None and (ts is None or ts < since):
                            continue
                        if until is not None and (ts is None or ts > until):
                            continue
                        rows.append(d)
            except OSError:
                pass

            def _stamp(d):
                return (time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(d["ts"]))
                        if d.get("ts") else "")
            if fmt == "jsonl":
                body = "\n".join(json.dumps(d) for d in rows) + ("\n" if rows else "")
                mime = "application/x-ndjson"
            elif fmt == "csv":
                import csv as _csv
                import io as _io
                buf = _io.StringIO()
                wcsv = _csv.writer(buf)
                wcsv.writerow(["utc_time", "turn", "kind", "note"])
                for d in rows:
                    wcsv.writerow([_stamp(d), d.get("turn", ""), d.get("kind", ""),
                                   d.get("note", "")])
                body, mime = buf.getvalue(), "text/csv"
            else:
                body = "\n".join(f"{_stamp(d)} t{d.get('turn', '?')} [{d.get('kind', '')}] "
                                 f"{d.get('note', '')}" for d in rows) + ("\n" if rows else "")
                mime = "text/plain; charset=utf-8"
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
            return self._send(200, body, mime,
                              download=f"phoenix-logs-{stamp}.{fmt}")
        if self.path.startswith("/api/logs"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            try:
                limit = min(10000, max(50, int(q.get("limit", ["1000"])[0])))
            except ValueError:
                limit = 1000
            return self._send(200, json.dumps({
                "events": anchor.event_log(limit),
                "total": anchor.event_count(),
            }))
        if self.path == "/api/stats":
            self._visitor()
            vs = anchor.visitor_stats()           # from the permanent record
            m = anchor.metrics_summary()
            _ev, agents_ever = anchor.careers_count()
            return self._send(200, json.dumps({
                "online_now": vs["online_now"],
                "visitors_today": vs["today"],
                "visitors_total": vs["total"],
                "pageviews_today": m.get("pageviews", {}).get("today", 0),
                "pageviews_total": m.get("pageviews", {}).get("total", 0),
                "public_chats_total": m.get("public_chats", {}).get("total", 0),
                "agents_alive": len(_S["villagers"]),
                "agents_ever": agents_ever,
                "turn": _S["turn"],
                "generation": anchor.generation(),
                "brain": brain.brain_name(),
                "model_calls": anchor.model_calls_stats()["calls"],
            }))
        if self.path == "/api/state":
            self._visitor()
            return self._send(200, json.dumps(_snapshot()))
        if self.path == "/api/chats":
            with _LOCK:
                return self._send(200, json.dumps(_chats_snapshot()))
        if self.path == "/api/rules":
            return self._send(200, json.dumps(_rules_data()))
        if self.path == "/api/braincheck":
            # Diagnostic: one raw model call, error surfaced verbatim (not swallowed).
            if not brain.available():
                return self._send(200, json.dumps({"ok": False, "why": "no BRAIN_API_KEY in env"}))
            try:
                p = brain.provider()
                out = brain._chat([{"role": "user", "content": "Reply with the single word: alive"}],
                                  200, 0.0, "braincheck")
                return self._send(200, json.dumps({"ok": True, "model": p["model"],
                                                   "base_url": p["base_url"], "reply": out,
                                                   "raw": dict(brain.LAST_RAW),
                                                   "native": dict(brain.NATIVE)}))
            except Exception as e:
                return self._send(200, json.dumps({"ok": False, "model": brain._model(),
                                                   "error": str(e)[:600]}))
        if self.path == "/mechanic" or self.path.startswith("/api/mechanic"):
            code, ctype, body = _mechanic_web().handle_get(self.path)
            if ctype.startswith("text/html"):
                self._count_view()
                body = _page(body)                 # the house palette, like every page
            return self._send(code, body, ctype)
        self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        # Tiered auth. When CONSOLE_TOKEN is set: spectating is free, POWER needs the
        # token — and with PUBLIC_CHAT=1, /api/chat stays open (rate-limited) so the
        # public can talk to the agents but never command the world. Controlled chaos:
        # visitors may try to talk the fleet into breaking its constitution; the
        # refusals are the show, and every message lands in the permanent log.
        tok = os.environ.get("CONSOLE_TOKEN", "")
        if tok and self.headers.get("X-Console-Token", "").strip() != tok.strip() and not self._admin_token_ok():
            # (the admin token is the stronger key: it opens everything the console token does)
            if self.path == "/api/chat" and os.environ.get("PUBLIC_CHAT", "") == "1":
                h = self._visitor()
                now = time.time()
                if now - Handler._CHAT_LAST.get(h, 0) < 8:
                    return self._send(429, json.dumps(
                        {"error": "easy — one message every 8 seconds"}))
                Handler._CHAT_LAST[h] = now
                anchor.metric_bump("public_chats")
            else:
                return self._send(401, json.dumps({"error": "console token required", "needs": "console"}))
        if self.path.startswith("/api/admin/"):         # POWER; full reset also needs ADMIN_TOKEN
            return self._admin_post()
        if self.path == "/api/models/test":             # POWER: spends a real model call
            mt = Handler._MODEL_TEST
            wait = MODEL_TEST_GAP_S - (time.time() - mt["last"])
            if wait > 0:
                return self._send(429, json.dumps({"error": f"one test every {MODEL_TEST_GAP_S}s — try again in {int(wait) + 1}s"}))
            if not mt["lock"].acquire(blocking=False):
                return self._send(409, json.dumps({"error": "another model test is running"}))
            try:
                mt["last"] = time.time()
                target = str(self._read_json().get("target") or "")[:200]
                return self._send(200, json.dumps(brain.test_model(target)))
            finally:
                mt["last"] = time.time()
                mt["lock"].release()
        if self.path.startswith("/api/mechanic/"):      # POWER: gated by the token above
            code, ctype, body = _mechanic_web().handle_post(self.path, self._read_json())
            return self._send(code, body, ctype)
        if self.path.startswith("/api/improve/"):       # POWER: the gate is a human act
            import improve
            body = self._read_json()
            action = self.path.rsplit("/", 1)[1]
            actor = "console-token" if tok else "console"
            if action == "run":
                if improve._STATE["running"]:
                    return self._send(409, json.dumps({"status": "busy", "note": improve._STATE["current"]}))
                threading.Thread(target=improve.cycle, args=("manual",), daemon=True).start()
                return self._send(202, json.dumps({"status": "started"}))
            if action == "approve":
                return self._send(200, json.dumps(improve.approve(int(body.get("id") or 0), actor)))
            if action == "revert":
                return self._send(200, json.dumps(improve.revert(int(body.get("id") or 0), actor)))
            if action == "reject":
                return self._send(200, json.dumps(improve.reject(int(body.get("id") or 0),
                                                                 str(body.get("reason") or ""), actor)))
            return self._send(404, json.dumps({"error": "no such improve action"}))
        if self.path in ("/api/v2/client", "/api/v2/samples"):   # your own clients: owner only
            ok, why = self._reset_secret_ok()
            if not ok:
                return self._send(403 if why == "disabled" else 401, json.dumps(_CLIENTS_LOCKED[why]))
            ag = _agency()
            if not ag:
                return self._send(404, json.dumps({"error": "the agency is off (AGENCY=0)"}))
            body = self._read_json()
            if self.path == "/api/v2/samples":
                return self._send(200, json.dumps({"ok": True, "samples": ag.set_samples(bool(body.get("on")))}))
            res = ag.add_brief(body, _S["turn"])
            return self._send(200 if res.get("ok") else 400, json.dumps(res))
        if self.path == "/api/v2/brief":                # the agency's gate: send a draft to its client
            body = self._read_json()
            ag = _agency()
            try:
                bid = int(body.get("id", 0))
            except (TypeError, ValueError):
                bid = 0
            if not ag or not bid or body.get("decision") not in ("approve", "reject"):
                return self._send(400, json.dumps({"error": "id and decision (approve or reject) required"}))
            if ag.is_real(bid):                          # a private client's draft: owner only
                ok, why = self._reset_secret_ok()
                if not ok:
                    return self._send(403 if why == "disabled" else 401, json.dumps(_CLIENTS_LOCKED[why]))
            return self._send(200, json.dumps(ag.decide(bid, body["decision"], _S["turn"])))
        if self.path == "/api/resume":
            body = self._read_json()
            uid, decision = body.get("unit_id"), body.get("decision")
            if not uid or decision not in ("approve", "reject", "dismiss", "back-to-work"):
                return self._send(400, json.dumps({"error": "unit_id and a valid decision required"}))
            age_before = sim.world()["age"]
            with _LOCK:
                sim.resume(_GRAPH, uid, decision)
            anchor.career_add(uid, _S["turn"], "gate",
                              f"human decided: {decision} at the irreversible gate")
            if (uid.startswith("herald") and decision == "approve"
                    and sim.world()["age"] == age_before):
                # The approval could not be executed — say so where the human is,
                # never let a click silently do nothing (IV.6).
                w2, cost2 = sim.world(), sim.advance_cost()
                short = ", ".join(f"{r} short {max(0, cost2[r] - w2[r]):,}"
                                  for r in cost2 if w2[r] < cost2[r]) or "unknown"
                anchor.record(_S["turn"], "gate",
                              f"your APPROVAL was received but the treasury cannot pay: {short} "
                              f"(need food {cost2['food']:,} + gold {cost2['gold']:,})")
                anchor.msg_send("chief", "Chief Governor",
                                f"Your approval arrived, but the treasury is short: {short}. "
                                f"The fleet is accumulating — a new herald will return to your "
                                f"gate the moment we can pay.")
            if uid.startswith("herald"):
                _set_gate_clock(None)             # the wait is over; stop pricing it
                _S["notified"] = {k for k in _S["notified"] if not k.startswith(("gate:", "gate2:"))}
            if uid.startswith("herald") and _S.get("herald_decision"):
                anchor.decision_close(_S["herald_decision"],
                                      outcome=f"human decision: {decision} — age now {sim.world()['age']}")
                _S["herald_decision"] = None
            return self._send(200, json.dumps(_snapshot()))
        if self.path == "/api/vision":
            key = self._read_json().get("vision")
            if key not in V.VISIONS:
                return self._send(400, json.dumps({"error": "unknown vision"}))
            with _LOCK:
                _adopt_vision(key)               # only the human adopts (Constitution I)
            return self._send(200, json.dumps(_snapshot()))
        if self.path == "/api/spawn":
            with _LOCK:
                ok, msg = _op_add(self._read_json().get("resource", ""))
            return self._send(200 if ok else 409, json.dumps({"ok": ok, "detail": msg, **_snapshot()}))
        if self.path == "/api/terminate":
            uid = self._read_json().get("unit_id")
            if not uid:
                return self._send(400, json.dumps({"error": "unit_id required"}))
            with _LOCK:
                _op_terminate(uid)
            return self._send(200, json.dumps(_snapshot()))
        if self.path == "/api/order":
            body = self._read_json()
            with _LOCK:
                ok = _op_order(body.get("unit_id", ""), body.get("resource", ""))
            return self._send(200 if ok else 400, json.dumps(_snapshot()))
        if self.path == "/api/cap":
            with _LOCK:
                ok = _op_cap(self._read_json().get("token_cap"))
            return self._send(200 if ok else 400, json.dumps(_snapshot()))
        if self.path == "/api/reset":
            # Operator-ordered WORLD RESET: wipe the game world and economy, then exit —
            # the platform restarts us fresh. The anchor's memory (skills, reasoning,
            # chats, knowledge, learned yields) lives in its own DB and the permanent
            # event log is append-only: neither is EVER deleted. New worlds start with
            # everything past generations learned.
            anchor.record(_S["turn"], "operator",
                          "WORLD RESET ordered — wiping the game world and restarting "
                          "(memory and event log retained)")
            def _wipe_and_restart():
                time.sleep(0.7)                   # let the response flush first
                for p in (sim.DB, sim.DB + "-wal", sim.DB + "-shm"):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
                os._exit(1)                        # supervisor restarts a clean process
            threading.Thread(target=_wipe_and_restart, daemon=True).start()
            return self._send(200, json.dumps({"ok": True, "restarting": True}))
        if self.path == "/api/work":
            # one worker cycle against the live brain — the model call and the test
            # subprocess run in-request, outside the game lock
            import worker as WK
            import workspace as WS
            WS.init()
            agent = (self._read_json().get("agent") or "dev-01").strip()[:24] or "dev-01"
            if not brain.available():
                return self._send(400, json.dumps(
                    {"error": "no brain configured — the worker needs a model"}))
            try:
                result = WK.work_cycle(agent)
            except Exception as e:
                return self._send(500, json.dumps({"error": str(e)[:300]}))
            return self._send(200, json.dumps(result))
        if self.path in ("/api/apps/remove", "/api/apps/build"):
            import studio
            studio.init_once()
            body = self._read_json()
            if self.path.endswith("/remove"):
                actor = "console-token" if tok else "console"
                return self._send(200, json.dumps(studio.remove(int(body.get("id") or 0), actor)))
            if not brain.available():
                return self._send(400, json.dumps({"error": "no brain configured — agents need a model"}))
            agent = str(body.get("agent") or "").strip()[:24] or (random.choice(_S["villagers"]) if _S["villagers"] else "dev-01")
            if studio._LOCK.locked():
                return self._send(409, json.dumps({"error": "an agent is already building"}))
            threading.Thread(target=studio.build, args=(agent, "The operator invited you."), daemon=True).start()
            return self._send(202, json.dumps({"status": "offered", "agent": agent}))
        if self.path == "/api/archive":
            # Run tonight's archive now — the same code path the scheduler uses,
            # so the button and the clock can never drift apart.
            rep = anchor.archive_night()
            _S["last_archive"] = rep
            return self._send(200, json.dumps(rep))
        if self.path == "/api/workreset":
            import workspace as WS
            WS.init()
            restored = WS.reset_sandbox()
            anchor.record(_S["turn"], "operator",
                          f"sandbox reset — {', '.join(restored)} restored; training tasks reopen")
            return self._send(200, json.dumps({"ok": True, "restored": restored}))
        if self.path == "/api/chat":
            body = self._read_json()
            thread, text = body.get("thread", ""), (body.get("body") or "").strip()
            if not thread or not text:
                return self._send(400, json.dumps({"error": "thread and body required"}))
            _chat_send(thread, text)              # takes the lock only around actions,
            return self._send(200, json.dumps(_chats_snapshot()))  # not the model call
        if self.path == "/api/development":
            action = self._read_json().get("action")
            ok, msg = False, ""
            with _LOCK:                       # NOTE: _snapshot() takes _LOCK — call it outside
                prop = _S["dev_proposal"]
                if not prop:
                    return self._send(400, json.dumps({"error": "no pending proposal"}))
                if action == "adopt":
                    ok, msg = sim.dev_add(prop["name"], prop.get("cost", {}), prop.get("kind", ""),
                                          prop.get("value", 0), prop.get("resource", ""),
                                          prop.get("rank", 2), prop.get("source", ""), prop.get("visual"))
                    dev_ev = anchor.record(_S["turn"], "development",
                                           f"human adopted '{prop['name']}'" if ok else f"adopt failed: {msg}")
                    if prop.get("did"):
                        anchor.decision_close(prop["did"], dev_ev,
                                              outcome="human adopted" if ok else f"adopt failed: {msg}")
                    if prop.get("idea_id"):
                        _ideas().mark(prop["idea_id"], "adopted" if ok else "failed", "human adopted" if ok else msg)
                    _set_dev_proposal(None)
                elif action == "reject":
                    ok, msg = True, f"rejected {prop['name']}"
                    dev_ev = anchor.record(_S["turn"], "development", f"human rejected '{prop['name']}'")
                    if prop.get("did"):
                        anchor.decision_close(prop["did"], dev_ev, outcome="human rejected")
                    if prop.get("idea_id"):
                        _ideas().mark(prop["idea_id"], "rejected", "human rejected")
                    _set_dev_proposal(None)
                else:
                    return self._send(400, json.dumps({"error": "action must be adopt|reject"}))
            return self._send(200 if ok else 400, json.dumps({"ok": ok, "detail": msg, **_snapshot()}))
        if self.path == "/api/constitution":
            text = (self._read_json().get("text") or "").strip()
            if not text:
                return self._send(400, json.dumps({"error": "text required"}))
            with _LOCK:
                anchor.config_set("constitution", text)
                anchor.charter_invalidate()   # X.1: the next decision cites the NEW rules
                after = anchor.charter(refresh=True)
                anchor.record(_S["turn"], "constitution",
                              f"the human amended the constitution → {after['stamp']}")
                anchor.msg_send("internal", "Chief Governor",
                                "The constitution was amended by the human — re-briefing the fleet.")
            return self._send(200, json.dumps({"ok": True, **_rules_data()}))
        if self.path == "/api/amend":
            note = (self._read_json().get("note") or "").strip()
            with _LOCK:
                draft = brain.think("the Chief Governor", _situation(),
                                    f"Draft one new constitution article (title + one rule) about: {note or 'improving governance'}.")
            if not draft:
                draft = ("## Proposed article\n\n- (No model configured — set BRAIN_API_KEY to have the "
                         "Chief Governor draft amendments. Meanwhile, edit the text directly.)")
            return self._send(200, json.dumps({"draft": draft}))
        if self.path == "/api/ingest":
            body = self._read_json()
            topic = (body.get("topic") or "").strip()
            if not topic:
                return self._send(400, json.dumps({"error": "topic required"}))
            fact = brain.research(topic) or (body.get("fact") or "").strip()   # model call: no lock
            source = brain.brain_name() if (brain.available() and fact) else (body.get("source") or "operator")
            if not fact:
                return self._send(400, json.dumps({"error": "no model configured; provide a fact"}))
            # Article VI.2: the source is recorded AND CHECKED; unverified
            # knowledge stays on the record but never steers a decision
            v = anchor.ingest(topic, source, fact, body.get("quote", ""))
            return self._send(200, json.dumps({"verified": v["verified"],
                                               "reason": v["reason"], **_snapshot()}))
        self._send(404, json.dumps({"error": "not found"}))


# ── One palette, one definition ───────────────────────────────────────────────
#
# The token block had been copy-pasted into ten page constants and drifted into six
# variants; the gold alone appeared as a raw literal 28 times. A value defined ten
# times is not a token, it is a convention nobody can enforce — and fixing three
# contrast failures meant a scripted find-and-replace across every page.
#
# BASE is the settlement's palette. A page that deliberately looks different — the
# workboard is the code world, in green rather than amber — declares only its
# DIFFERENCE, so divergence is visible in one line instead of hidden inside a copy.
PALETTE = {
    "bg": "#f5f5f7",
    "panel": "#ffffff",
    "line": "#e5e5ea",
    "ink": "#1d1d1f",
    "dim": "#6e6e73",
    "food": "#d70015",
    "wood": "#a05a00",
    "gold": "#b25000",
    "wait": "#b25000",
    "idle": "#d70015",
    "done": "#1f7a35",
    "run": "#0066cc",
    "ok": "#1f7a35",
    "warn": "#b25000",
    "bad": "#c4281c",
    "mine": "#e8f6ec",
    "blue": "#0066cc",
    "green": "#1f7a35",
    "red": "#d70015",
    "alert": "#d70015",
    "sub": "#6e6e73",
    "gather": "#7a6400",
    "purple": "#8944ab",
    "teal": "#0e7490",
    "pink": "#d30f45",
    "indigo": "#3634a3",
    "cold": "#86868b",
    "open": "#2e9a4a"
}
_TOKENS = (":root{" + ";".join(f"--{k}:{v}" for k, v in PALETTE.items())
           + ';--sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Inter,system-ui,sans-serif'
           + ';--mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace}')
# The same values reach hand-drawn SVG, which cannot read CSS custom properties from
# an attribute — so JS gets the palette as an object rather than another set of hex
# literals nobody would remember to update.
PALETTE_JS = "const C=" + json.dumps(PALETTE) + ";"


# ── One navigation, one set of shared rules ───────────────────────────────────
#
# Every page used to carry its own link list, each a different subset, so some pages
# could not be reached from others. NAV is the one list, in groups; the page you are
# on is marked by its path. NAV_CSS is the shared layer every page wears on top of its
# own rules: the nav, the gate marker, the one icon set, the focus ring.
NAV_GROUPS = (
    (("/map", "Map"), ("/map3d", "3D world"), ("/babylon", "Babylon"), ("/utopia", "Utopia")),
    (("/agents", "Agents"), ("/chats", "Chats"), ("/comms", "Conversations"), ("/language", "Language"),
     ("/network", "Network"),
     ("/skills", "Skills"), ("/leaderboard", "Leaderboard"), ("/work", "Workboard"),
     ("/apps", "Apps")),
    (("/flow", "Decision flow"), ("/rules", "Rules"), ("/logs", "Logs")),
    (("/models", "Models"), ("/mechanic", "Mechanic"), ("/improve", "Self-improvement"),
     ("/research", "Research"), ("/admin", "Admin")),
)
# The menu a person sees is five places: the work board, the team, the clients, the apps,
# and More. Every older page still lives under More, in its group, so nothing is lost.
NAV_MAIN = (("/v2#work", "Work"), ("/v2#team", "Team"), ("/v2#clients", "Clients"), ("/v2#apps", "Apps"))
NAV_GROUP_NAMES = ("The world", "The team", "Rules", "System")
NAV = ('<nav class=gnav aria-label="Phoenix"><a class=brand href="/v2">Phoenix</a>'
       + "".join(f'<a class=gm href="{h}">{t}</a>' for h, t in NAV_MAIN)
       + '<details class=gmore><summary>More</summary><div class=gpop>'
       + "".join(f'<div><b>{NAV_GROUP_NAMES[n - 1]}</b>'
                 + "".join(f'<a data-g={n} href="{h}">{t}</a>' for h, t in g) + "</div>"
                 for n, g in enumerate(NAV_GROUPS, 1))
       + '<div><b>Live views</b><a data-g=1 href="/v2?view=atrium">Atrium, in 3D</a>'
       '<a data-g=1 href="/v2?view=office">Office, in 3D</a><a data-g=4 href="/">Classic home</a></div>'
       + "</div></details></nav><script>(function(){var p=location.pathname.replace(/\\/$/,'')||'/';"
       "document.querySelectorAll('.gnav a').forEach(function(a){"
       "if(a.getAttribute('href')===p){a.setAttribute('aria-current','page');"
       "if(a.closest('.gmore'))a.closest('.gmore').classList.add('cur')}});"
       "document.addEventListener('click',function(e){var m=document.querySelector('.gmore');"
       "if(m&&m.open&&!m.contains(e.target))m.open=false})})()</script>")
_ICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
         "stroke='black' stroke-width='1.75' stroke-linecap='round' stroke-linejoin='round'%3E{}%3C/svg%3E")
NAV_CSS = (
    # A light, frosted bar with five places. Under More, each group of older pages has
    # its own colour, so the world, the team, the rules and the machinery read apart.
    ".gnav{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:4px;height:56px;padding:0 24px;"
    "background:rgba(245,245,247,.8);-webkit-backdrop-filter:saturate(180%) blur(20px);backdrop-filter:saturate(180%) blur(20px);"
    "border-bottom:1px solid rgba(0,0,0,.08);"
    "font:500 14px/18px var(--sans,-apple-system,BlinkMacSystemFont,system-ui,sans-serif)}"
    ".gnav a{text-decoration:none}"
    ".gnav .gm,.gmore>summary{flex:none;color:var(--ink,#1d1d1f);padding:6px 14px;border-radius:980px;"
    "transition:background-color .15s ease}"
    ".gnav .gm:hover,.gmore>summary:hover{background:rgba(0,0,0,.05)}"
    ".gnav .gm[aria-current=page],.gmore.cur>summary{background:var(--ink,#1d1d1f);color:#fff}"
    ".gnav .brand{display:flex;align-items:center;gap:8px;color:var(--ink,#1d1d1f);font-weight:600;font-size:17px;margin-right:16px}"
    ".gnav .brand:before{content:'';width:22px;height:22px;border-radius:7px;"
    "background:conic-gradient(from 200deg,#ff9f0a,#ff375f,#bf5af2,#0a84ff,#30d158,#ff9f0a)}"
    ".gmore{position:relative}.gmore>summary{list-style:none;cursor:pointer}.gmore>summary::-webkit-details-marker{display:none}"
    ".gmore>summary:after{content:'';display:inline-block;width:6px;height:6px;margin-left:8px;border:solid currentColor;"
    "border-width:0 1.5px 1.5px 0;transform:rotate(45deg) translateY(-3px);opacity:.6}"
    ".gpop{position:absolute;top:44px;left:0;display:grid;grid-template-columns:repeat(5,max-content);gap:24px;padding:20px 24px;"
    "background:#fff;border-radius:18px;box-shadow:0 2px 4px rgba(0,0,0,.05),0 12px 32px rgba(0,0,0,.12)}"
    ".gpop div{display:flex;flex-direction:column;gap:2px}"
    ".gpop b{font-size:12px;font-weight:500;color:var(--dim,#6e6e73);margin-bottom:4px}"
    ".gpop a{--c:var(--blue,#0066cc);color:var(--ink,#1d1d1f);font-weight:400;padding:4px 0;white-space:nowrap}"
    ".gpop a[data-g='1']{--c:var(--green,#1f7a35)}.gpop a[data-g='2']{--c:var(--blue,#0066cc)}"
    ".gpop a[data-g='3']{--c:var(--gold,#b25000)}.gpop a[data-g='4']{--c:var(--purple,#8944ab)}"
    ".gpop a:hover,.gpop a[aria-current=page]{color:var(--c)}"
    ".gpop a[aria-current=page]{font-weight:600}"
    "@media (max-width:760px){.gnav{padding:0 12px;gap:0}.gnav .brand{font-size:0;gap:0;margin-right:8px}"
    ".gnav .gm,.gmore>summary{padding:6px 10px}.gmore{position:static}"
    ".gpop{position:fixed;top:60px;left:12px;right:12px;grid-template-columns:1fr 1fr;gap:16px}}"
    ":focus-visible{outline:3px solid rgba(0,113,227,.5);outline-offset:2px}"
)
_SHARED_CSS = NAV_CSS + (
    # The light layer every console page wears on top of its own rules: white cards on
    # a soft grey ground, the system font, pill buttons, quiet hairlines.
    "body{font-family:var(--sans);-webkit-font-smoothing:antialiased;background:var(--bg);color:var(--ink)}"
    "body>header{background:var(--bg);border-bottom:0;padding-top:32px;padding-bottom:16px}"
    "body>header h1{font-size:28px;line-height:34px;font-weight:600;letter-spacing:-.01em;color:var(--ink)}"
    "b,strong{font-weight:600}"
    "pre,code,kbd,.num,td.num,th.num,.mono{font-family:var(--mono)}"
    ".card,.panel,section.card{background:var(--panel);border:0;border-radius:18px;"
    "box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.05)}"
    ".card h2{font-size:17px;line-height:22px;font-weight:600;color:var(--ink);letter-spacing:-.01em;border-bottom-color:var(--line)}"
    "th{color:var(--dim);font-weight:500}td,th{border-bottom-color:var(--line)}"
    "button{font-family:var(--sans);font-weight:500;border-radius:980px;border:0;background:#e8e8ed;color:var(--ink);"
    "transition:background-color .15s ease,transform .1s ease}"
    "button:hover{background:#dcdce1}button:active{transform:scale(.97)}"
    "button.ok,button.go,button.primary{background:var(--blue);color:#fff}"
    "button.ok:hover,button.go:hover,button.primary:hover{background:#0058b0}"
    "button.no,button.stop{background:#fdecec;color:var(--red)}button.no:hover,button.stop:hover{background:#fbdcdc}"
    "input,select,textarea{font-family:var(--sans);background:#fff;color:var(--ink);border:1px solid #d2d2d7;border-radius:10px}"
    "input:focus,select:focus,textarea:focus{border-color:var(--blue);outline:none;box-shadow:0 0 0 4px rgba(0,113,227,.15)}"
    "a{color:var(--blue)}"
    ".kpi{background:none;gap:12px}.kpi>div{background:var(--panel);border-radius:14px;box-shadow:0 1px 2px rgba(0,0,0,.04)}"
".gatemark{display:inline-block;color:var(--gold);border:1px solid currentColor;border-radius:4px;"
    "padding:0 6px;margin-right:8px;font-size:11px;line-height:16px;vertical-align:1px}"
    ".gate td:first-child{box-shadow:inset 2px 0 0 var(--gold)}"
    ".ic{display:inline-block;width:14px;height:14px;margin-right:4px;vertical-align:-2px;background:currentColor;"
    "-webkit-mask:var(--i) center/contain no-repeat;mask:var(--i) center/contain no-repeat}"
    ".ic-warn{--i:url(\"" + _ICON.format("%3Cpath d='m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3'/%3E"
                                        "%3Cpath d='M12 9v4'/%3E%3Cpath d='M12 17h.01'/%3E") + "\")}"
    ".ic-lock{--i:url(\"" + _ICON.format("%3Crect width='18' height='11' x='3' y='11' rx='2'/%3E"
                                        "%3Cpath d='M7 11V7a5 5 0 0 1 10 0v4'/%3E") + "\")}"
)


def _page(html: str, **differs) -> str:
    """Give a page the shared palette, plus the tokens it deliberately differs on,
    the shared rules on top of its own, and the one navigation above its header."""
    css = _TOKENS
    if differs:
        css += ":root{" + ";".join(f"--{k}:{v}" for k, v in differs.items()) + "}"
    html = html.replace("</style>", _SHARED_CSS + "</style>", 1).replace("<header", NAV + "\n<header", 1)
    return html.replace("/*TOKENS*/", css).replace("/*PALETTE_JS*/", PALETTE_JS)


PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>The Governor — Age of Empires</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 var(--sans)}
header{padding:16px 24px;border-bottom:1px solid var(--line);background:var(--bg)}
.top{display:flex;gap:20px;align-items:center;flex-wrap:wrap}
h1{font-size:15px;margin:0;white-space:nowrap}
.vision{flex:1;min-width:280px}
.vname{color:var(--gold);font-size:12px}
.pbar{height:16px;background:#f7f7f6;border:1px solid var(--line);border-radius:8px;overflow:hidden;margin-top:4px}
.pfill{height:100%;background:var(--gold);color:var(--bg);font-size:11px;line-height:14px;padding-right:4px;transition:width .4s ease;text-align:right}
.vmeta{display:flex;gap:16px;font-size:12px;color:var(--dim);flex-wrap:wrap}
.ops{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:12px;font-size:12px;color:var(--dim)}
.ops select,.ops input{background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font:inherit}
.navlink{color:var(--dim)}
.age{font-size:12px;color:var(--dim);white-space:nowrap}
.res{display:flex;gap:16px;flex-wrap:wrap}.r b{font-weight:500}.r{color:var(--dim)}.r.food b{color:var(--food)}.r.wood b{color:var(--wood)}.r.gold b{color:var(--gold)}
main{padding:16px;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));max-width:1200px;margin:0 auto}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;max-height:340px;overflow:auto}
.card h2{position:sticky;top:0;background:var(--panel);z-index:2}
.wide{grid-column:1/-1;max-height:420px}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top;white-space:normal;overflow-wrap:normal;word-break:keep-all}
th{color:var(--dim);font-weight:500;font-size:10px;position:sticky;top:41px;background:var(--panel);white-space:nowrap}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.pill{white-space:nowrap}
.pill{display:inline-flex;gap:8px;align-items:center;padding:2px 8px;border-radius:6px;font-size:11px}
.dot{width:7px;height:7px;border-radius:50%}
.running{color:var(--run)}.running .dot{background:var(--run)}
.awaiting_approval{color:var(--wait)}.awaiting_approval .dot{background:var(--wait)}
.idle{color:var(--idle)}.idle .dot{background:var(--idle)}.done{color:var(--done)}.done .dot{background:var(--done)}
button{font:inherit;padding:4px 12px;border-radius:6px;border:1px solid var(--line);cursor:pointer;background:#f0f0ee;color:var(--ink)}
button.ok{border-color:#e1f2d1;background:#edf6e6;color:var(--green)}button.no{border-color:#f2d8d0;background:#f6e9e6;color:var(--alert)}
.gate td{background:#f2f1ef}.empty{padding:16px;color:var(--dim)}
.tech{display:flex;flex-wrap:wrap;gap:8px;padding:12px 16px}
.chip{padding:4px 12px;border-radius:6px;border:1px solid var(--line);font-size:12px;color:var(--dim)}
.chip.on{border-color:#e1f2d1;background:#eef8e9;color:var(--green)}
.chip button{margin-left:8px;padding:2px 8px;font-size:11px}
.propose{padding:12px 16px;background:#f3f2f1;border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.propose .why{color:var(--dim);font-size:12px}.propose-none{padding:12px 16px;color:var(--dim);font-size:12px}
.log{margin:0;padding:12px 16px;font-size:12px;line-height:1.7}
.log div{color:var(--dim)}.log .k-build,.log .k-goal{color:var(--green)}.log .k-gate,.log .k-approve{color:var(--gold)}
.log .k-reap{color:var(--alert)}.log .k-vision{color:var(--gold)}.log .k-spawn,.log .k-retask{color:var(--ink)}
.log .k-board{color:var(--blue)}.log .k-promote{color:var(--green)}.log .k-cap,.log .k-waste,.log .k-error{color:var(--alert)}
.log .k-gather{color:var(--gather)}.log .k-skill{color:var(--gold);font-weight:500}.log .k-governor,.log .k-operator{color:var(--gold)}.log .k-message,.log .k-ingest,.log .k-vision-change,.log .k-rebrief{color:var(--blue)}
.kv{padding:12px 16px}.kv div{display:flex;justify-content:space-between;border-bottom:1px solid var(--line);padding:4px 0}
.kv b{color:var(--gold)}.foot{color:var(--dim);font-size:11px;text-align:center;padding-bottom:16px}
.badge{padding:2px 8px;border-radius:6px;font-size:11px;border:1px solid var(--line)}
.badge.t0{color:var(--dim)}.badge.t1{color:var(--blue);border-color:#d1d9ea}.badge.t2{color:var(--gold);border-color:#e3e2df;background:#f3f2f1}
.mini{display:inline-block;width:70px;height:7px;background:#f7f7f6;border:1px solid var(--line);border-radius:5px;overflow:hidden;vertical-align:middle;margin-right:8px}
.minifill{display:block;height:100%;background:var(--gold)}
</style>
<header>
  <div class=top>
    <h1>The Governor</h1>
    <div class=vision>
      <div class=vname id=vname>&mdash;</div>
      <div class=pbar><div class=pfill id=pfill></div></div>
    </div>
    <span class=age id=age>&mdash;</span>
    <div class="res" id=res></div>
  </div>
  <div class=vmeta id=vmeta></div>
  <div class=ops>
    <span>Add villager</span>
    <select id=addres><option value="">auto</option><option>food</option><option>wood</option><option>gold</option></select>
    <button class=ok onclick=addAgent()>Add</button>
    <span>Cap</span><input id=capin type=number step=10000 style="width:110px">
    <button onclick=setCap()>Set</button>
    <span id=capprop class=why></span>
    <span>Learn</span><input id=topicin placeholder="topic" style="width:130px">
    <button onclick=ingest()>Ingest</button>
    <span id=brainmode></span>
    <span id=pubstats></span>
  </div>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main>
  <div class="card wide"><h2>Fleet</h2>
    <table><thead><tr><th>Unit</th><th>Task</th><th>State</th><th class=num>Rounds</th><th class=num>Compute</th></tr></thead>
      <tbody id=fleet></tbody></table></div>
  <div class="card wide"><h2>Command queue &mdash; you gate the irreversible Age-up</h2>
    <table><tbody id=queue></tbody></table><div class=empty id=queueEmpty>Nothing awaiting a human.</div></div>
  <div class=card><h2>Development &mdash; ranked tree (<span id=devcount>0</span> built)</h2>
    <div id=devprop></div><div class=tech id=tech></div></div>
  <div class=card><h2>Knowledge (the anchor)</h2><div class=kv id=know></div></div>
  <div class=card><h2>Balance sheet &mdash; assets &amp; liabilities</h2><div class=kv id=balance></div></div>
  <div class="card wide"><h2>Roster &mdash; status earned by measured contribution</h2>
    <table><thead><tr><th>Agent</th><th>Role</th><th class=num>Contribution</th><th>Progress to promotion</th><th class=num>Budget</th></tr></thead>
      <tbody id=roster></tbody></table></div>
  <div class=card><h2>Board of Governors &mdash; quorum for agent creation</h2><div class=kv id=boardp></div></div>
  <div class="card wide"><h2>Strategy &mdash; the Board proposes, you adopt the Vision</h2>
    <div id=proposal></div>
    <div class=tech id=visions></div></div>
  <div class="card wide"><h2>Event log &mdash; permanent (<span id=evcount>0</span> total)
    &nbsp;<select id=logfilter onchange=renderLog() style="background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:2px 8px;font:inherit"><option value="">all kinds</option></select></h2>
    <div class=log id=log></div></div>
  <p class=foot>director auto-plays &middot; live over the checkpointer + World + anchor &middot; the game state is the oracle</p>
</main>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
async function tick(){
  let d; try{ d=await (await fetch('/api/state')).json() }catch(e){ return }
  const v=d.vision;
  vname.textContent=v.name+(v.goal_met?' · met':'');
  pfill.style.width=v.progress+'%'; pfill.textContent=v.progress>8?v.progress+'% ':'';
  vmeta.innerHTML=`<span>turn ${d.turn}</span>
    <span>age ${v.age_pct}% &middot; dev ${v.dev_pct}% &middot; econ ${v.econ_pct}%</span>
    <span>side-effects ${v.side_effects}/${v.side_effect_budget} ${v.within_budget?'&#10003;':'<i class="ic ic-warn"></i>'}</span>
    <span>extra value +${v.extra_value_pct}%</span>
    <span>compute ${d.spent.toLocaleString()}/${d.cap.toLocaleString()}</span>`;
  age.textContent=d.world.age;
  res.innerHTML=`<span class="r food">food <b>${d.world.food}</b></span>
    <span class="r wood">wood <b>${d.world.wood}</b></span>
    <span class="r gold">gold <b>${d.world.gold}</b></span>`;
  fleet.innerHTML=d.units.map(u=>`<tr><td>${esc(u.unit_id)}</td><td>${esc(u.task)}</td>
    <td><span class="pill ${u.status}"><span class=dot></span>${u.status.replace(/_/g,' ')}</span></td>
    <td class=num>${u.steps}</td><td class=num>${u.tokens.toLocaleString()}</td></tr>`).join('')
    || '<tr><td class=empty colspan=5>no active agents</td></tr>';
  const pend=d.units.filter(u=>u.pending);
  queueEmpty.style.display=pend.length?'none':'block';
  queue.innerHTML=pend.map(u=>{const irr=u.pending&&u.pending.reversible===false;
    return `<tr class="${irr?'gate':''}"><td>${esc(u.unit_id)}</td>
      <td>${irr?'<span class=gatemark>gate</span>':''}${esc((u.pending&&u.pending.action)||u.task)}</td>
      <td style=text-align:right>
        <button class=ok onclick="decide('${esc(u.unit_id)}','${irr?'approve':'back-to-work'}')">${irr?'Approve':'Re-task'}</button>
        <button class=no onclick="decide('${esc(u.unit_id)}','${irr?'reject':'dismiss'}')">${irr?'Reject':'Dismiss'}</button>
      </td></tr>`}).join('');
  devcount.textContent=d.dev_total_built||0;
  const ranks={};(d.dev_catalog||[]).forEach(x=>{(ranks[x.rank]=ranks[x.rank]||[]).push(x)});
  const roman=['','I','II','III','IV'];
  tech.innerHTML=Object.keys(ranks).sort().map(r=>
    `<div style="width:100%;color:var(--dim);font-size:10px;margin:4px 0 0">Rank ${roman[r]||r}</div>`+
    ranks[r].map(x=>`<span class="chip ${x.built?'on':''}" title="${esc(x.effect)} — cost ${esc(JSON.stringify(x.cost))}">`+
      `${esc(x.name)}${x.custom?' · custom':''}${x.built>1?' ×'+x.built:''}${x.built?' ✓':''}</span>`).join('')).join('');
  const dp=d.dev_proposal;
  devprop.innerHTML=dp?`<div class=propose><b>Governor proposes:</b> ${esc(dp.name)} — ${esc(dp.why||'')}
      <span class=why>[board ${esc(dp.board||'')}, source ${esc(dp.source||'')}]</span>
      <button class=ok onclick="devAct('adopt')">Adopt</button>
      <button class=no onclick="devAct('reject')">Reject</button></div>`:'';
  const kn=d.knowledge;
  know.innerHTML=`<div><span>facts learned</span><b>${kn.facts}</b></div>
    <div><span>best resource</span><b>${kn.best_resource||'&mdash;'}</b></div>
    ${Object.entries(kn.learned_yields||{}).map(([r,y])=>`<div><span>avg ${r} yield</span><b>${y}</b></div>`).join('')}
    <div><span>external facts (${esc(d.brain)})</span><b>${d.external_count||0}</b></div>
    ${(d.external||[]).slice(0,3).map(x=>`<div><span>${x.verified?'&#10003;':'<i class="ic ic-warn"></i>'} ${esc(x.topic)} <i>[${esc(x.source)}]</i></span><b title="${esc(x.fact)}&#10;&#10;${esc(x.reason||'')}" style="color:${x.verified?'var(--done)':'var(--idle)'}">${x.verified?'verified':'unverified'}</b></div>`).join('')}
    <div><span><b style=color:var(--gold)>skills (wisdom)</b></span><b>${d.skills_count||0}</b></div>
    ${(d.skills||[]).slice(0,3).map(x=>`<div><span style="white-space:normal">${esc(x.lesson)}</span></div>`).join('')}`;
  const bs=d.balance||{};
  balance.innerHTML=`
    <div><span>current assets (stock)</span><b>${(bs.current_total||0).toLocaleString()}</b></div>
    ${Object.entries(bs.current_assets||{}).map(([r,v])=>`<div><span>&nbsp;&nbsp;${r}${r==='food'&&bs.food_cap?` (cap ${bs.food_cap.toLocaleString()}, spoils above)`:''}</span><b>${v.toLocaleString()}</b></div>`).join('')}
    <div><span>fixed assets (at build cost)</span><b>${(bs.fixed_assets||0).toLocaleString()}</b></div>
    ${Object.entries(bs.conditions||{}).map(([n,c])=>`<div><span>&nbsp;&nbsp;${esc(n)} condition</span><b style="color:${c>70?'var(--ok,#599933)':c>40?'#a27b16':'#b71515'}">${c}%</b></div>`).join('')}
    <div><span>disrepair liability</span><b style="color:var(--alert)">-${(bs.disrepair_liability||0).toLocaleString()}</b></div>
    <div><span>intangibles</span><b>${(bs.intangibles||{}).lessons||0} lessons &middot; ${(bs.intangibles||{}).external_facts||0} facts</b></div>
    <div><span>outstanding compute</span><b>${(bs.outstanding_compute||0).toLocaleString()}</b></div>
    ${bs.waiting_on_human?`<div><span style="color:var(--gold)"><span class=gatemark>gate</span>frozen behind your decision</span><b style="color:var(--gold)">${esc(bs.waiting_on_human)}</b></div>`:''}
    <div><span><b>Net worth</b></span><b>${(bs.net_worth||0).toLocaleString()}</b></div>`;
  brainmode.textContent='brain: '+d.brain; d_brain_rule=(d.brain==='rule-based');
  roster.innerHTML=(d.roster||[]).map(a=>{const pct=a.next_at?Math.min(100,Math.round(100*a.contribution/a.next_at)):100;
    return `<tr><td>${esc(a.agent)}</td><td><span class="badge t${a.tier}">${esc(a.role)}</span></td>
      <td class=num>${a.contribution.toLocaleString()}</td>
      <td><span class=mini><span class=minifill style="width:${pct}%"></span></span>${a.next_at?pct+'%':'max tier'}</td>
      <td class=num>${a.budget.toLocaleString()}</td></tr>`}).join('')
    || '<tr><td class=empty colspan=5>no agents enlisted yet</td></tr>';
  const bd=d.board, lv=bd.last;
  boardp.innerHTML=`<div><span>governors</span><b>${bd.governors.join(', ')}</b></div>
    <div><span>quorum</span><b>${bd.quorum} of ${bd.governors.length}</b></div>`
    +(lv?`<div><span>last: ${esc(lv.proposal)}</span><b>${lv.approved?'approved':'blocked'} ${lv.tally}</b></div>
      <div><span>ballots</span><b>${Object.entries(lv.ballots).map(([g,v])=>g+(v?' ✓':' ✗')).join('  ')}</b></div>`:'');
  const st=d.strategy;
  proposal.innerHTML=st.proposal
    ? `<div class=propose><b>Board proposal:</b> ${esc(st.proposal.action)} &rarr; <b>${esc(st.proposal.name)}</b>
        <span class=why>${esc(st.proposal.why)}</span>
        <button class=ok onclick="adopt('${esc(st.proposal.vision)}')">Adopt</button></div>`
    : `<div class=propose-none>Board holding &mdash; current vision on track. You can still re-point it below.</div>`;
  visions.innerHTML=st.options.map(o=>`<span class="chip ${o.key===st.current_key?'on':''}">${esc(o.name)}`
    +(o.key===st.current_key?' &check;':`<button onclick="adopt('${o.key}')">Adopt</button>`)+`</span>`).join('');
  window._events=d.events; renderLog();
  evcount.textContent=(d.event_count||0).toLocaleString();
  if(document.activeElement!==capin) capin.value=d.cap;
  const cp=d.cap_proposal;
  capprop.innerHTML=cp?`Board: ${esc(cp.action)} to <b>${cp.cap.toLocaleString()}</b> <button onclick="applyCap(${cp.cap})">Apply</button>`:'';
}
function renderLog(){
  const evs=window._events||[];
  const kinds=[...new Set(evs.map(e=>{const m=e.match(/\\[([\\w-]+)\\]/);return m?m[1]:''}).filter(Boolean))].sort();
  if(kinds.join()!==window._kinds){window._kinds=kinds.join();const cur=logfilter.value;
    logfilter.innerHTML='<option value="">all kinds</option>'+kinds.map(k=>`<option ${k===cur?'selected':''}>${k}</option>`).join('');}
  const f=logfilter.value;
  log.innerHTML=evs.filter(e=>!f||e.indexOf('['+f+']')>=0).map(e=>{
    const m=e.match(/\\[([\\w-]+)\\]/);const k=m?m[1]:'';return `<div class="k-${k}">${esc(e)}</div>`}).join('');
}
async function post(url,body){
  const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify(body||{})});
  if(r.status===401){const t=prompt('Console token required:');if(t){localStorage.setItem('ctok',t);return post(url,body)}}
  tick();}
async function loadStats(){
  try{const s=await (await fetch('/api/stats')).json();
    pubstats.innerHTML=`${s.online_now} watching &middot; ${s.visitors_today} today &middot; `+
      `${s.visitors_total.toLocaleString()} all-time &middot; ${s.agents_alive} agents alive &middot; ${s.agents_ever.toLocaleString()} ever`;
  }catch(e){}}
loadStats(); setInterval(loadStats,10000);
function decide(unit_id,decision){post('/api/resume',{unit_id,decision});}
function adopt(vision){post('/api/vision',{vision});}
function addAgent(){post('/api/spawn',{resource:addres.value});}
function setCap(){const v=parseInt(capin.value);if(v)post('/api/cap',{token_cap:v});}
function applyCap(v){post('/api/cap',{token_cap:v});}
function devAct(action){post('/api/development',{action});}
function ingest(){const t=topicin.value.trim();if(!t)return;topicin.value='';
  const fact=d_brain_rule?prompt('No model configured — enter a fact about "'+t+'":'):null;
  post('/api/ingest',{topic:t,fact:fact||''});}
let d_brain_rule=true;
tick(); setInterval(tick,1000);
</script>
</html>""")


AGENTS_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Agent Health — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:16px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold)}
.ops{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-left:auto}
select,input,button{background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font:inherit}
button{cursor:pointer;background:#f0f0ee}button.ok{border-color:#e1f2d1;background:#edf6e6;color:var(--green)}
button.no{border-color:#f2d8d0;background:#f6e9e6;color:var(--alert)}
main{padding:20px;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));max-width:1200px;margin:0 auto}
.a{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}
.a.overwork{border-color:var(--bad)}
.a h3{margin:0 0 2px;font-size:14px}.badge{font-size:11px;padding:2px 8px;border:1px solid var(--line);border-radius:6px;color:var(--dim)}
.badge.t1{color:var(--blue)}.badge.t2{color:var(--gold)}
.work{color:var(--dim);margin:8px 0}
.hbar{height:12px;background:#f7f7f6;border:1px solid var(--line);border-radius:6px;overflow:hidden;margin:8px 0}
.hfill{height:100%}
.stat{display:flex;justify-content:space-between;color:var(--dim);padding:2px 0}.stat b{color:var(--ink)}
.flag{color:var(--bad);font-weight:500}.ctl{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
.empty{grid-column:1/-1;color:var(--dim);padding:32px;text-align:center}
</style>
<header>
  <h1>Agent health</h1>
  
  
  
  
  
  <div class=ops>
    <span>Add</span>
    <select id=addres><option value="">auto</option><option>food</option><option>wood</option><option>gold</option></select>
    <button class=ok onclick=addAgent()>Add villager</button>
    <span>Cap</span><input id=capin type=number step=10000 style="width:110px"><button onclick=setCap()>Set</button>
  </div>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<div id=syshealth style="max-width:1200px;margin:12px auto 0;padding:0 20px"></div>
<main id=grid></main>
<div style="max-width:1200px;margin:0 auto 24px;padding:0 20px">
  <div class=a>
    <h3>Hall of records — every agent ever, permanently <span id=hallmeta style="color:var(--dim);font-weight:normal"></span>
      <span style="float:right;font-weight:normal">
        <a href="/api/careers/export?format=csv" style="color:var(--gold);font-size:11px">&#8681; careers csv</a> &middot;
        <a href="/api/careers/export?format=jsonl" style="color:var(--gold);font-size:11px">jsonl</a> &middot;
        <a href="/api/health/export?format=csv" style="color:var(--gold);font-size:11px">&#8681; health telemetry csv</a>
      </span></h3>
    <div id=hall style="max-height:420px;overflow:auto"></div>
  </div>
</div>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const RES=['food','wood','gold'];
function hcolor(h){return h>50?'var(--ok)':h>20?'var(--warn)':'var(--bad)'}
async function tick(){
  let d; try{ d=await (await fetch('/api/state')).json() }catch(e){ return }
  if(document.activeElement!==capin) capin.value=d.cap;
  const sy=d.system||{};
  syshealth.innerHTML=`<div class=a style="border-color:${sy.driver_ok?'var(--line)':'var(--bad)'}">
    <h3>System health ${sy.stall?'<span class=flag><i class="ic ic-warn"></i>stalled (Article IX)</span>':sy.driver_ok?'<span style=color:var(--ok)>&#10003; nominal</span>':'<span class=flag><i class="ic ic-warn"></i>DRIVER STALLED</span>'}</h3>
    ${sy.stall?`<div class=stat><span><i class="ic ic-warn"></i>stall</span><b style="color:var(--alert)">${esc(sy.stall)}</b></div>`:''}
    <div class=stat><span>brain</span><b>${esc(sy.brain||'—')}</b></div>
    <div class=stat><span>uptime</span><b>${Math.floor((sy.uptime_s||0)/60)}m ${(sy.uptime_s||0)%60}s &middot; tick ${sy.tick_s}s &middot; last turn ${sy.last_turn_age_s}s ago</b></div>
    <div class=stat><span>fleet</span><b>${sy.fleet} agents &middot; avg health ${sy.avg_health}%</b></div>
    <div class=stat><span>fleet burn</span><b>${(sy.fleet_burn_per_turn||0).toLocaleString()} compute/turn &middot; cap ${sy.spend_pct}% used${sy.birth_throttle&&sy.birth_throttle!=='1'?` &middot; <span class=flag>births throttled &times;${sy.birth_throttle}</span>`:''}</b></div>
    <div class=stat><span>lifetime burn</span><b>${(sy.lifetime_burn||0).toLocaleString()} compute ever &middot; value ${sy.value_per_1k} contribution per 1k</b></div>
    <div class=stat><span>errors (recent)</span><b>${sy.errors_recent}</b></div>
    <div class=stat><span>storage</span><b>${esc(sy.storage||'—')}</b></div>
    <div class=stat><span>data volume</span><b style="color:${(sy.disk&&sy.disk.used_pct>=80)?'#b71515':'inherit'}">${sy.disk?`${sy.disk.used_pct}% full &middot; ${sy.disk.free_mb}MB free of ${sy.disk.total_mb}MB`:'—'}${(sy.disk&&sy.disk.used_pct>=80)?' &middot; <span class=flag><i class="ic ic-warn"></i>at 100% the world stops governing</span>':''}</b></div>
    ${sy.storage_faults?`<div class=stat><span><i class="ic ic-warn"></i>failed writes</span><b style="color:var(--alert)">${sy.storage_faults.toLocaleString()} &middot; last at ${esc(sy.storage_last_fault||'—')} &middot; the anchor is not recording</b></div>`:''}
    <div class=stat><span>memory</span><b>${esc(sy.memory||'—')}</b></div>
    <div class=stat><span>nightly archive</span><b>${(sy.archives&&sy.archives.length)?`${sy.archives.length} file${sy.archives.length===1?'':'s'} &middot; newest ${esc(sy.archives[0].name)} (${sy.archives[0].mb}MB) &middot; <a href="#" style="color:var(--gold)" onclick="archiveNow(this);return false">run now</a>`:`none yet &middot; runs after 02:00 UTC &middot; <a href="#" style="color:var(--gold)" onclick="archiveNow(this);return false">run now</a>`}</b></div>
    ${sy.human_gate?`<div class=stat><span><span class=gatemark>gate</span>waiting on you</span><b style="color:var(--gold)">${esc(sy.human_gate)} &middot; <a href="/" style="color:var(--gold)">decide on the console</a></b></div>`:''}
  </div>`;
  const a=d.agents||[];
  grid.innerHTML=a.length? a.map(x=>`<div class="a ${x.overwork?'overwork':''}">
    <h3>${esc(x.uid)} <span class="badge t${x.tier}">${esc(x.role)}</span> ${x.overwork?'<span class=flag><i class="ic ic-warn"></i>overworking</span>':''}</h3>
    <div class=work>working on: <b>${esc(x.task)}</b> &middot; node ${esc(x.node)} &middot; ${esc(x.status)}${x.order?` &middot; order: gather ${esc(x.order)}`:''}</div>
    <div>health ${x.health}% &middot; utilisation ${x.utilisation_pct}%</div>
    <div class=hbar><div class=hfill style="width:${x.health}%;background:${hcolor(x.health)}"></div></div>
    <div class=stat><span>compute / budget</span><b>${x.tokens.toLocaleString()} / ${x.budget.toLocaleString()}</b></div>
    <div class=stat><span>burn rate</span><b>${(x.burn_per_turn||0).toLocaleString()} /turn &middot; age ${x.age_turns} turns</b></div>
    <div class=stat><span>efficiency</span><b>${x.efficiency} contribution per 1k compute</b></div>
    <div class=stat><span>est. service left</span><b>${x.eta_turns==null?'—':x.eta_turns+' turns'}</b></div>
    <div class=stat><span>contribution</span><b>${x.contribution.toLocaleString()}</b></div>
    <div class=ctl>
      <select id="ord-${esc(x.uid)}">${RES.map(r=>`<option>${r}</option>`).join('')}</select>
      <button onclick="order('${esc(x.uid)}')">Send order</button>
      <button class=no onclick="term('${esc(x.uid)}')">Terminate</button>
    </div></div>`).join('') : '<div class=empty>No agents enlisted yet — the fleet is being staffed, or add one above.</div>';
}
async function post(u,b){
  const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify(b||{})});
  if(r.status===401){const t=prompt('Console token required:');if(t){localStorage.setItem('ctok',t);return post(u,b)}}
  tick();}
function addAgent(){post('/api/spawn',{resource:addres.value});}
function setCap(){const v=parseInt(capin.value);if(v)post('/api/cap',{token_cap:v});}
function order(uid){const r=document.getElementById('ord-'+uid).value;post('/api/order',{unit_id:uid,resource:r});}
function term(uid){if(confirm('Terminate '+uid+'? This retires the agent (gated).'))post('/api/terminate',{unit_id:uid});}
async function hallTick(){
  let d; try{ d=await (await fetch('/api/careers')).json() }catch(e){ return }
  hallmeta.textContent=` · ${d.agents_ever} agents recorded · ${d.events_total} career events · memory is permanent`;
  hall.innerHTML=(d.careers||[]).map(c=>{
    const born=c.events.find(e=>e.event==='born');
    const end=[...c.events].reverse().find(e=>e.event==='retired'||e.event==='terminated');
    const hd=c.health;
    return `<div style="border-top:1px solid var(--line);padding:8px 2px">
      <b>g${c.gen}&middot;${esc(c.uid)}</b>
      <span style="color:var(--dim)"> — ${born?`born t${born.turn}`:''}${end?` &rarr; ${esc(end.event)} t${end.turn}`:' &middot; serving'}</span>
      ${hd?`<span style="color:var(--dim);font-size:11px"> &middot; health log: ${hd.samples.toLocaleString()} samples &middot; min ${hd.min}% &middot; avg ${hd.avg}% &middot; avg load ${hd.avg_util}% &middot; <a href="/api/health/export?uid=${encodeURIComponent(c.uid)}&gen=${c.gen}&format=csv" style="color:var(--gold)">&#8681; telemetry</a></span>`:''}
      <div style="color:var(--dim);font-size:11px;margin-top:2px">${c.events.map(e=>`t${e.turn} ${e.ts?new Date(e.ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):''} <b style="color:var(--ink)">${esc(e.event)}</b> ${esc(e.detail||'')}`).join('<br>')}</div>
    </div>`}).join('')||'<div class=empty>No careers recorded yet — they begin at the next birth.</div>';
}
async function archiveNow(el){
  el.textContent='archiving…';
  try{ const r=await (await fetch('/api/archive',{method:'POST'})).json();
    el.textContent=r.ran?`archived ${r.events_archived.toLocaleString()} events, ${r.freed_mb}MB freed`
                        :`skipped — ${r.reason}`;
  }catch(e){ el.textContent='archive failed' }
  setTimeout(tick,1500);
}
tick(); setInterval(tick,1000);
hallTick(); setInterval(hallTick,5000);
</script>
</html>""", bad="#ad0b0b")


CHATS_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Chats — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none;margin-left:8px}
.wrap{flex:1;display:flex;min-height:0}
.side{width:260px;border-right:1px solid var(--line);overflow:auto;flex-shrink:0}
.p{padding:12px 16px;border-bottom:1px solid var(--line);cursor:pointer}
.p:hover{background:#f0f0ef}.p.sel{background:#efeeed;border-left:3px solid var(--gold)}
.p .n{display:flex;justify-content:space-between}.p .n b{font-size:13px}
.badge{font-size:10px;padding:0 8px;border:1px solid var(--line);border-radius:6px;color:var(--dim)}
.p .last{color:var(--dim);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.main{flex:1;display:flex;flex-direction:column;min-width:0}
.msgs{flex:1;overflow:auto;padding:16px;display:flex;flex-direction:column;gap:8px}
.m{max-width:75%;padding:8px 12px;border-radius:10px;border:1px solid var(--line);background:var(--panel)}
.m.mine{align-self:flex-end;background:var(--mine);border-color:#e1f2d1}
.m .s{font-size:10px;color:var(--dim);margin-bottom:2px}
.compose{display:flex;gap:8px;padding:12px;border-top:1px solid var(--line)}
input{flex:1;background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px 12px;font:inherit}
button{background:#edf6e6;color:var(--green);border:1px solid #e1f2d1;border-radius:8px;padding:8px 16px;cursor:pointer;font:inherit}
.hint{color:var(--dim);padding:16px}
</style>
<header><h1>Chats</h1></header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<div class=wrap>
  <div class=side id=side></div>
  <div class=main>
    <div class=msgs id=msgs><div class=hint>Select a conversation. Agents, the Board and the Chief Governor message you here; reply to each, or broadcast to All.</div></div>
    <div class=compose><input id=box placeholder="Message… (try 'gather gold' to an agent)" onkeydown="if(event.key==='Enter')send()">
      <button onclick=send()>Send</button></div>
  </div>
</div>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
let sel='internal', data={participants:[],threads:{},broadcast:[],internal:[]};
async function load(){ try{ data=await (await fetch('/api/chats')).json() }catch(e){ return } render(); }
function lastOf(key){ if(key==='internal')return (data.internal.slice(-1)[0]||{}).body||'';
  if(key==='all')return (data.broadcast.slice(-1)[0]||{}).body||''; return (data.participants.find(p=>p.key===key)||{}).last||''; }
function render(){
  const parts=[{key:'internal',name:'Internal (AI \\u2194 AI)',role:'system'},
               {key:'all',name:'All (broadcast)',role:'everyone'}].concat(data.participants);
  side.innerHTML=parts.map(p=>`<div class="p ${p.key===sel?'sel':''}" onclick="pick('${p.key}')">
      <div class=n><b>${esc(p.name)}</b><span class=badge>${esc(p.role)}</span></div>
      <div class=last>${esc(lastOf(p.key)||'—')}</div></div>`).join('');
  const msgs=sel==='internal'?(data.internal||[]):sel==='all'?data.broadcast:(data.threads[sel]||[]);
  const box=document.getElementById('msgs');
  const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit'}):'—';
  box.innerHTML=msgs.length?msgs.map(m=>`<div class="m ${m.mine?'mine':''}">
    <div class=s>${m.mine?'You':esc(m.sender)} &middot; ${when(m.ts)}</div>${esc(m.body)}</div>`).join(''):'<div class=hint>No messages yet — say hello.</div>';
  box.scrollTop=box.scrollHeight;
}
function pick(k){ sel=k; render(); }
async function send(){ const b=document.getElementById('box'); const t=b.value.trim(); if(!t) return; b.value='';
  const r=await fetch('/api/chat',{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify({thread:sel,body:t})});
  if(r.status===401){const tk=prompt('Console token required:');if(tk){localStorage.setItem('ctok',tk);b.value=t;return send()}return}
  data=await r.json(); render(); }
load(); setInterval(load,2000);
</script>
</html>""")


RULES_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Rules & Constitution — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:16px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
main{max-width:1000px;margin:0 auto;padding:20px;display:grid;gap:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.card h2{font-size:12px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-size:10px;}
.p{padding:12px 16px}.chip{display:inline-block;padding:2px 8px;border:1px solid var(--line);border-radius:6px;margin:2px;color:var(--dim)}
pre{white-space:pre-wrap;word-break:break-word;padding:16px;margin:0;font:12px/1.6 ui-monospace,Menlo,Consolas,monospace;color:var(--ink)}
pre .h{color:var(--gold);font-weight:500}
textarea{width:100%;min-height:340px;background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:12px;font:12px/1.6 ui-monospace,Menlo,Consolas,monospace}
.row{display:flex;gap:8px;margin-top:8px;flex-wrap:wrap}
.row input{flex:1;min-width:220px;background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px;font:inherit}
.row button,button{cursor:pointer;background:#edf6e6;color:var(--green);border:1px solid #e1f2d1;border-radius:8px;padding:8px 16px;font:inherit}
</style>
<header><h1>Rules and constitution</h1>
  </header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main id=main>loading…</main>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
function money(o){return Object.entries(o).map(([k,v])=>`${v} ${k}`).join(', ')}
function mdlite(t){return esc(t).split('\\n').map(l=>{
  if(/^#{1,6}\\s/.test(l))return '<span class=h>'+l.replace(/^#+\\s/,'')+'</span>';
  return l;}).join('\\n')}
async function load(){
  let d; try{ d=await (await fetch('/api/rules')).json() }catch(e){ main.textContent='failed to load'; return }
  main.innerHTML=`
  <div class=card><h2>World limits</h2><div class=p>
    Spend cap: <b>${d.cap.toLocaleString()}</b> compute &middot; idle flagged after <b>${d.idle_after_s}s</b> &middot;
    ages: ${d.ages.map(a=>`<span class=chip>${esc(a)}</span>`).join('')}</div></div>

  <div class=card><h2>Resources &amp; base yield (per gather round; ${d.quota} rounds per cycle)</h2>
    <table><tr><th>Resource</th><th>Base yield</th></tr>
    ${Object.entries(d.resources).map(([r,y])=>`<tr><td>${esc(r)}</td><td>${y}</td></tr>`).join('')}</table></div>

  <div class=card><h2>Development — buildings &amp; tech</h2>
    <table><tr><th>Structure</th><th>Cost</th><th>Effect</th></tr>
    ${Object.entries(d.structures).map(([k,v])=>`<tr><td>${esc(k)}</td><td>${esc(money(v.cost))}</td><td>${esc(v.effect)}</td></tr>`).join('')}</table></div>

  <div class=card><h2>Irreversible action — advancing the Age (gated)</h2><div class=p>
    Era prices grow <b>&times;${d.advance_growth}</b> per age — real growth is exponential.
    The Board must judge the treasury ready (quorum vote) before a herald reaches the gate;
    the final approval is always human.</div>
    <table><tr><th>Advance</th><th>Price</th></tr>
    ${Object.entries(d.advance_costs||{}).map(([age,c])=>`<tr><td>${esc(age)} &rarr;</td><td>${esc(money(c))}</td></tr>`).join('')}</table></div>

  <div class=card><h2>Capability tiers — status earned by contribution</h2>
    <table><tr><th>Tier</th><th>Budget</th><th>Promote at</th><th>Capabilities</th></tr>
    ${d.tiers.map(t=>`<tr><td>${esc(t.name)}</td><td>${t.budget.toLocaleString()}</td><td>${t.promote_at??'— (top)'}</td><td>${t.can.map(c=>`<span class=chip>${esc(c)}</span>`).join('')}</td></tr>`).join('')}</table></div>

  <div class=card><h2>Board of Governors</h2><div class=p>
    ${d.board.governors.map(g=>`<span class=chip>${esc(g)}</span>`).join('')} &middot; quorum <b>${d.board.quorum} of ${d.board.governors.length}</b> to approve a token-maxing power (agent creation).</div></div>

  <div class=card><h2>Visions the Board may propose (only the human adopts)</h2>
    <table><tr><th>Vision</th><th>Target age</th><th>Buildings</th><th>Resources</th><th>Side-effect budget</th></tr>
    ${Object.values(d.visions).map(v=>`<tr><td>${esc(v.name)}</td><td>${esc(v.target_age)}</td><td>${v.target_buildings}</td><td>${v.target_resources}</td><td>${v.max_side_effects}</td></tr>`).join('')}</table></div>

  <div class=card><h2>The Constitution — editable (only the human adopts)</h2><div class=p>
    <textarea id=cons>${esc(d.constitution)}</textarea>
    <div class=row>
      <button onclick=saveCons()>Save constitution</button>
      <input id=amendnote placeholder="ask the Chief Governor to draft an amendment about…">
      <button onclick=draftAmend()>AI draft &rarr; append</button>
    </div></div></div>`;
}
async function saveCons(){const t=document.getElementById('cons').value;
  const rr=await fetch('/api/constitution',{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify({text:t})});
  if(rr.status===401){const tk=prompt('Console token required:');if(tk){localStorage.setItem('ctok',tk);return saveCons()}return}
  const b=event.target;b.textContent='Saved ✓';setTimeout(()=>b.textContent='Save constitution',1500);}
async function draftAmend(){const note=document.getElementById('amendnote').value;
  const r0=await fetch('/api/amend',{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify({note})});
  if(r0.status===401){const tk=prompt('Console token required:');if(tk){localStorage.setItem('ctok',tk);return draftAmend()}return}
  const r=await r0.json();
  document.getElementById('cons').value+='\\n\\n'+(r.draft||'');}
load();
</script>
</html>""")


LOGS_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Logs — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;height:100vh;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
select,input,button{background:#f7f7f6;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:4px 8px;font:inherit}
button{cursor:pointer}button.on{border-color:#e1f2d1;background:#edf6e6;color:var(--green)}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
.log{flex:1;overflow:auto;padding:12px 20px}
.log div{white-space:pre-wrap;word-break:break-word;color:var(--dim);padding:2px 0}
.k-build,.k-goal,.k-promote{color:var(--green)}.k-gate,.k-approve,.k-governor,.k-operator,.k-vision{color:var(--gold)}
.k-reap,.k-cap,.k-waste,.k-error{color:var(--alert)}.k-board,.k-message,.k-ingest,.k-proposal,.k-development,.k-constitution,.k-vision-change,.k-rebrief{color:var(--blue)}
.k-skill{color:var(--gold);font-weight:500}.k-gather{color:var(--gather)}.k-spawn,.k-retask,.k-turn{color:var(--ink)}
mark{background:#e3e2df;color:#fff}
</style>
<header>
  <h1>Logs</h1>
  
  <select id=kind><option value="">all kinds</option></select>
  <input id=search placeholder="search text…" style="min-width:180px">
  <select id=limit><option>300</option><option selected>1000</option><option>5000</option><option>10000</option></select>
  <button id=pauseBtn onclick=togglePause()>Pause</button>
  <span style="color:var(--dim);font-size:11px">from</span><input id=tfrom type=datetime-local title="UTC" style="color-scheme:dark">
  <span style="color:var(--dim);font-size:11px">to</span><input id=tto type=datetime-local title="UTC" style="color-scheme:dark">
  <select id=fmt><option value=txt>txt</option><option value=csv>csv</option><option value=jsonl>jsonl</option></select>
  <button class=on onclick=exportLogs()>Export file</button>
  <span class=meta><span id=shown>0</span> shown &middot; <span id=total>0</span> total (permanent)</span>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<div class=log id=log></div>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
let paused=false, events=[];
function togglePause(){paused=!paused;pauseBtn.textContent=paused?'Resume':'Pause';pauseBtn.classList.toggle('on',paused);}
function kindOf(e){const m=e.match(/\\[([\\w-]+)\\]/);return m?m[1]:''}
function render(){
  const kinds=[...new Set(events.map(kindOf).filter(Boolean))].sort();
  if(kinds.join()!==window._k){window._k=kinds.join();const cur=kind.value;
    kind.innerHTML='<option value="">all kinds</option>'+kinds.map(k=>`<option ${k===cur?'selected':''}>${k}</option>`).join('');}
  const f=kind.value, s=search.value.toLowerCase();
  const rows=events.filter(e=>(!f||kindOf(e)===f)&&(!s||e.toLowerCase().includes(s))&&inWindow(e));
  shown.textContent=rows.length.toLocaleString();
  log.innerHTML=rows.map(e=>{let h=esc(e);
    if(s){const i=h.toLowerCase().indexOf(s);if(i>=0)h=h.slice(0,i)+'<mark>'+h.slice(i,i+s.length)+'</mark>'+h.slice(i+s.length);}
    return `<div class="k-${kindOf(e)}">${h}</div>`}).join('');
}
async function load(){
  if(paused)return;
  try{const d=await (await fetch('/api/logs?limit='+limit.value)).json();
    events=d.events||[]; total.textContent=(d.total||0).toLocaleString(); render();}catch(e){}
}
function exportLogs(){
  // exports the FULL permanent log (not just the lines loaded here), with the
  // current kind/text filters and the UTC time window applied server-side
  const p=new URLSearchParams();
  if(kind.value)p.set('kind',kind.value);
  if(search.value)p.set('q',search.value);
  if(tfrom.value)p.set('since',tfrom.value);
  if(tto.value)p.set('until',tto.value);
  p.set('format',fmt.value);
  location.href='/api/logs/export?'+p.toString();
}
function inWindow(e){
  if(!tfrom.value&&!tto.value)return true;
  const m=e.match(/^(\\w{3}) (\\d{2}) (\\d{2}:\\d{2}:\\d{2})/);
  if(!m)return !tfrom.value&&!tto.value;
  const months={Jan:0,Feb:1,Mar:2,Apr:3,May:4,Jun:5,Jul:6,Aug:7,Sep:8,Oct:9,Nov:10,Dec:11};
  const now=new Date(), d=new Date(Date.UTC(now.getUTCFullYear(),months[m[1]],+m[2],...m[3].split(':').map(Number)));
  if(tfrom.value&&d<new Date(tfrom.value+'Z'))return false;
  if(tto.value&&d>new Date(tto.value+'Z'))return false;
  return true;
}
kind.onchange=render; search.oninput=render; limit.onchange=load;
tfrom.onchange=render; tto.onchange=render;
load(); setInterval(load,2000);
</script>
</html>""")


LANGUAGE_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Language — Phoenix</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:1px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap}
h1{font-size:15px;margin:0}.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1150px;margin:0 auto;padding:16px;display:grid;gap:16px;grid-template-columns:1fr 1fr}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;overflow:hidden}.wide{grid-column:1/-1}
.card h2{font-size:12px;font-weight:500;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
.body{max-height:460px;overflow:auto;padding:0}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-size:11px;font-weight:400}
.tok{color:var(--gold)}.dim{color:var(--dim)}.wire{word-break:break-all}
input{width:100%;background:var(--bg);color:var(--ink);border:1px solid var(--line);border-radius:4px;padding:8px;font:inherit}
.pad{padding:12px 16px}.out{padding:12px 16px;white-space:pre-wrap}
button{background:none;border:1px solid var(--line);color:var(--gold);border-radius:4px;padding:4px 8px;font:inherit;cursor:pointer}
@media(max-width:800px){main{grid-template-columns:1fr}}
</style>
<header><h1>Language</h1><span class=meta id=meta>—</span></header>
<main>
  <div class=card><h2>Dictionary: words the agents coined</h2>
    <div class=pad><input id=q placeholder="Search a word or its meaning" aria-label="Search the dictionary"></div>
    <div class=body><table><thead><tr><th>Word</th><th>Meaning</th><th>Coined by</th><th>Uses</th></tr></thead>
    <tbody id=dict></tbody></table></div></div>
  <div class=card><h2>Translate</h2>
    <div class=pad><input id=tx placeholder="Paste agent text, e.g. bob, §strq today" aria-label="Agent text to translate"></div>
    <div class=out id=txo><span class=dim>English appears here.</span></div>
    <div class=pad><table><thead><tr><th>Form</th><th>Messages</th><th>Acted on</th><th>Model tokens vs English</th><th>Bytes vs English</th></tr></thead>
    <tbody id=forms></tbody></table></div></div>
  <div class="card wide"><h2>Recent agent messages: tap Translate to read one in English</h2>
    <div class=body><table><thead><tr><th>From → to</th><th>Form</th><th>As sent</th><th></th></tr></thead>
    <tbody id=msgs></tbody></table></div></div>
</main>
<script>
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pct=x=>(x>0?'−':'+')+Math.abs(Math.round(x*100))+'%';
async function dict(){const d=await (await fetch('/api/lang/dictionary?q='+encodeURIComponent(q.value))).json();
  document.getElementById('dict').innerHTML=d.words.map(w=>`<tr><td class=tok>${esc(w.token)}</td><td>${esc(w.phrase)}</td><td class=dim>${esc(w.coined_by)}</td><td>${w.uses}</td></tr>`).join('')||'<tr><td colspan=4 class=dim>No words yet. Agents coin one after a phrase is used 3 times.</td></tr>'}
function show(t){const o=document.getElementById('txo');if(t.error){o.textContent=t.error;return}
  o.innerHTML=(t.decrypted?`<div class=dim>Decrypted</div><div class=wire>${esc(t.decrypted)}</div>`:'')+
  (t.words&&t.words.length?`<div class=dim>Words</div>`+t.words.map(w=>`<span class=tok>${esc(w.token)}</span> = ${esc(w.phrase)}`).join('<br>'):'')+
  `<div class=dim>English</div><div>${esc(t.english)}</div>`}
async function tr(id){show(await (await fetch('/api/lang/translate?id='+id)).json());document.getElementById('txo').scrollIntoView({block:'nearest'})}
let tt;tx.addEventListener('input',()=>{clearTimeout(tt);tt=setTimeout(async()=>{if(!tx.value.trim())return;
  show(await (await fetch('/api/lang/translate?text='+encodeURIComponent(tx.value))).json())},250)});
let qt;q.addEventListener('input',()=>{clearTimeout(qt);qt=setTimeout(dict,200)});
async function load(){const s=await (await fetch('/api/lang')).json();
  document.getElementById('meta').textContent=`${s.messages} agent messages · ${s.lexicon.length} words · ${Math.round(s.sealed_share*100)}% sealed`;
  document.getElementById('forms').innerHTML=Object.entries(s.registers).map(([f,r])=>`<tr><td>${esc(f)}</td><td>${r.sent}</td><td>${Math.round(r.acted_share*100)}%</td><td>${pct(r.saving)}</td><td>${pct(r.byte_saving)}</td></tr>`).join('');
  const c=await (await fetch('/api/netdata')).json();
  document.getElementById('msgs').innerHTML=(c.recent||[]).filter(m=>m.lang).map(m=>`<tr><td>${esc(m.from)} → ${esc(m.to)}</td><td class=dim>${esc(m.lang)}${m.enc?' (sealed)':''}</td><td class=wire>${esc(m.wire)}</td><td><button data-id="${m.id}">Translate</button></td></tr>`).join('')||'<tr><td colspan=4 class=dim>No agent messages yet.</td></tr>'}
document.getElementById('msgs').addEventListener('click',e=>{const b=e.target.closest('button');if(b)tr(b.dataset.id)});
dict();load();setInterval(load,10000);
</script>
""")


SKILLS_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Skills & Reasoning — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1150px;margin:0 auto;padding:16px;display:grid;gap:16px;grid-template-columns:1fr 1fr}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.wide{grid-column:1/-1}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
.body{max-height:420px;overflow:auto}
.skill{padding:12px 16px;border-bottom:1px solid var(--line)}
.skill b{color:var(--gold)}.skill .m{color:var(--dim);font-size:11px}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-size:10px;}
td.why{color:var(--blue);white-space:normal}
.chip{display:inline-block;padding:2px 8px;border:1px solid var(--line);border-radius:6px;margin:2px;color:var(--dim);font-size:11px}
.actor-board{color:var(--blue)}.actor-governor{color:var(--gold)}.actor-director{color:var(--green)}
.empty{padding:16px;color:var(--dim)}
</style>
<header>
  <h1>Skills and reasoning</h1>
  
  <span class=meta><span id=nsk>0</span> skills &middot; <span id=nrs>0</span> reasoned decisions &middot; brain: <span id=br>—</span></span>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main>
  <div class=card><h2>Skills learned — wisdom across generations</h2><div class=body id=skills></div></div>
  <div class=card><h2>Capability ladder — what each rank may do</h2><div class=body id=tiers></div></div>
  <div class="card wide"><h2>Strategy reasoning — every decision and WHY it was taken</h2>
    <div class=body style="max-height:520px"><table>
      <thead><tr><th>Turn</th><th>Actor</th><th>Decision</th><th>Reasoning</th></tr></thead>
      <tbody id=reasons></tbody></table><div class=empty id=rEmpty>No decisions reasoned yet.</div></div></div>
</main>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'—';
async function tick(){
  let d; try{ d=await (await fetch('/api/skillsdata')).json() }catch(e){ return }
  nsk.textContent=d.skills_count; nrs.textContent=d.reasons_count; br.textContent=d.brain;
  skills.innerHTML=(d.skills||[]).map(s=>`<div class=skill>&#x1F4D6; <b>${esc(s.lesson)}</b>
      <div class=m>learned t${s.turn} &middot; ${when(s.ts)} &middot; ${esc(s.trigger)} &middot; ${esc(s.source)}</div></div>`).join('')
    || '<div class=empty>No lessons yet — the first retrospective fires when a vision completes or at turn 30.</div>';
  tiers.innerHTML=(d.tiers||[]).map((t,i)=>`<div class=skill><b>${i+1}. ${esc(t.name)}</b>
      <div class=m>budget ${t.budget.toLocaleString()} compute${t.promote_at?` &middot; promoted at ${t.promote_at.toLocaleString()} contribution`:' &middot; top rank'}</div>
      <div>${t.can.map(c=>`<span class=chip>${esc(c)}</span>`).join('')}</div></div>`).join('');
  const rs=d.reasons||[];
  rEmpty.style.display=rs.length?'none':'block';
  reasons.innerHTML=rs.map(r=>`<tr><td>t${r.turn}<div style="color:var(--dim);font-size:10px;white-space:nowrap">${when(r.ts)}</div></td>
    <td class="actor-${esc(r.actor)}">${esc(r.actor)}</td>
    <td>${esc(r.decision)}${r.authorized_by?`<div style="color:var(--dim);font-size:10px">auth: ${esc(r.authorized_by)}</div>`:''}</td>
    <td class=why>${esc(r.why)}
      ${r.outcome?`<div style="color:var(--green);font-size:11px">&rArr; ${esc(r.outcome)}</div>`:''}
      <div><a href="#" style="color:var(--gold);font-size:10px" onclick="trace(${r.id},this);return false">trace lineage</a><div id="tr-${r.id}"></div></div></td></tr>`).join('');
}
async function trace(id,el){
  const box=document.getElementById('tr-'+id);
  if(box.innerHTML){box.innerHTML='';return}
  let d; try{ d=await (await fetch('/api/lineage?id='+id)).json() }catch(e){ return }
  const lines=[...(d.derived_from||[]).map(x=>'&#8656; derived from '+esc(x)),
               ...(d.effect_chain||[]).map(x=>'&#8658; effect: '+esc(x)),
               ...(d.consequences||[]).map(x=>'&#8659; consequence: '+esc(x))];
  box.innerHTML=lines.length?lines.map(l=>`<div style="color:var(--dim);font-size:10px;padding-left:8px">${l}</div>`).join('')
    :'<div style="font-size:10px;color:var(--dim);padding-left:8px">no linked lineage yet (older decision)</div>';
}
tick(); setInterval(tick,3000);
</script>
</html>""")


LEADERBOARD_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Leaderboard — Phoenix Eval</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1200px;margin:0 auto;padding:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:auto;margin-bottom:16px}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{padding:8px 12px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--dim);font-size:10px;}
td.n{text-align:right}.best{color:var(--green);font-weight:500}
.empty{color:var(--dim);padding:24px;text-align:center}
.p{padding:12px 16px;color:var(--dim);line-height:1.6}
</style>
<header><h1>Eval leaderboard</h1>
  
  <span class=meta>current brain: <b id=br>—</b></span></header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main>
  <div class=card><h2>Live brain telemetry — every real call, permanently logged</h2>
    <div class=p id=telemetry>loading…</div></div>
  <div class=card><h2>Runs — same world, same constitution, different brains</h2>
    <table><thead><tr><th>Brain / label</th><th>When</th><th class=n>Turns</th><th>Age reached</th>
      <th class=n>Progress</th><th class=n>Net worth</th><th class=n>Value/1k</th>
      <th class=n>Waste</th><th class=n>Spoil evts</th><th class=n>Stall turns</th>
      <th class=n>Lessons</th><th class=n>Real tokens</th><th class=n>Errors</th><th class=n>Latency</th></tr></thead>
      <tbody id=rows></tbody></table>
    <div class=empty id=empty>No eval runs yet — run <b>python3 gov/evalrun.py --turns 120 --fresh</b> with a brain configured (BRAIN_BASE_URL / BRAIN_API_KEY / BRAIN_MODEL).</div>
    <div class=p>Scorecards are stored permanently in the anchor. Fairness rules in EVAL.md &sect;5:
      same seed, same turn budget, wipe memory between models, keep it between a model's own runs.</div></div>
</main>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
async function load(){
  let d; try{ d=await (await fetch('/api/evaldata')).json() }catch(e){ return }
  br.textContent=d.brain;
  const mc=d.model_calls||{};
  telemetry.innerHTML=`<b>${(mc.calls||0).toLocaleString()}</b> calls &middot; `+
    `<b>${((mc.prompt_tokens||0)+(mc.completion_tokens||0)).toLocaleString()}</b> real tokens `+
    `(${(mc.prompt_tokens||0).toLocaleString()} in / ${(mc.completion_tokens||0).toLocaleString()} out) &middot; `+
    `avg latency <b>${mc.avg_latency_ms||0}ms</b> &middot; errors <b>${mc.errors||0}</b>`;
  // Article III.5 — what the prompt ceiling actually cut. An empty readout is a
  // measurement ("nothing has overrun"), not an absence of one, so it says so.
  const po=d.prompt_overruns||{}, pf=Object.keys(po);
  telemetry.innerHTML+=`<br>prompt budget: `+(pf.length
    ? pf.map(f=>`<b>${esc(f)}</b> ${po[f].hits}&times; over ${po[f].limit} `+
                `(worst ${(po[f].worst||0).toLocaleString()}, `+
                `${(po[f].dropped||0).toLocaleString()} chars cut)`).join(' &middot; ')
    : 'no field has overrun its ceiling');
  const rs=d.runs||[];
  empty.style.display=rs.length?'none':'block';
  const bestP=Math.max(...rs.map(r=>r.progress_pct||0),0), bestV=Math.max(...rs.map(r=>r.value_per_1k||0),0);
  rows.innerHTML=rs.map(r=>`<tr>
    <td><b>${esc(r.label||r.brain||'?')}</b></td>
    <td>${r._ts?new Date(r._ts*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'—'}</td>
    <td class=n>${r.turns}</td><td>${esc(r.age||'—')}</td>
    <td class="n ${r.progress_pct===bestP&&bestP>0?'best':''}">${r.progress_pct}%</td>
    <td class=n>${(r.net_worth||0).toLocaleString()}</td>
    <td class="n ${r.value_per_1k===bestV&&bestV>0?'best':''}">${r.value_per_1k}</td>
    <td class=n>${r.waste_builds}</td><td class=n>${r.spoilage_events}</td>
    <td class=n>${r.stall_turns}</td><td class=n>${r.lessons_live}</td>
    <td class=n>${((r.real_prompt_tokens||0)+(r.real_completion_tokens||0)).toLocaleString()}</td>
    <td class=n>${r.real_errors||0}</td><td class=n>${r.avg_latency_ms||0}ms</td></tr>`).join('');
}
load(); setInterval(load,5000);
</script>
</html>""")


WORK_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Workboard — real work</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#edf3f1}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1150px;margin:0 auto;padding:16px;display:grid;gap:16px;grid-template-columns:1fr 1fr}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.wide{grid-column:1/-1}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line)}
.p{padding:12px 16px}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line)}
th{color:var(--dim);font-size:10px;}
.tag{padding:2px 8px;border:1px solid var(--line);border-radius:6px;font-size:11px}
.t-open{color:var(--red)}.t-done{color:var(--green)}.t-assigned{color:var(--gold)}
.bar{height:10px;background:#f1f5f4;border:1px solid var(--line);border-radius:6px;overflow:hidden;margin-top:8px}
.fill{height:100%;background:var(--green);transition:width .5s}
pre{margin:0;padding:12px 16px;overflow:auto;max-height:420px;color:var(--dim);font-size:12px}
button{background:#eaf2ef;color:var(--green);border:1px solid #dbe6e1;border-radius:8px;padding:8px 16px;cursor:pointer;font:inherit}
button:disabled{opacity:.4;cursor:wait}
input{background:#f1f5f4;color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:8px 12px;font:inherit;width:110px}
#result{white-space:pre-wrap;color:var(--dim)}
.log div{color:var(--dim);padding:2px 16px;font-size:12px}
</style>
<header><h1>Workboard <small style="color:var(--dim);font-size:12px;font-weight:400">real work, same constitution</small></h1>
  
  <span class=meta>brain: <b id=br>—</b> &middot; the test suite is the oracle</span></header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main>
  <div class="card wide"><h2>The milestone — make the suite green</h2><div class=p>
    <b id=suite>—</b> tests passing &middot; <span id=taskmeta>—</span>
    <div style="color:var(--dim);font-size:11px;margin-top:4px"><i class="ic ic-lock"></i>sandbox: <b id=sbox>—</b> (Article V)</div>
    <div class=bar><div class=fill id=fill style="width:0%"></div></div></div></div>
  <div class=card><h2>Tasks — derived from failing tests, closed only by the oracle</h2>
    <table><thead><tr><th>Task</th><th>Status</th><th>Solved by</th></tr></thead><tbody id=tasks></tbody></table></div>
  <div class=card><h2>Run a worker</h2><div class=p>
    Agent id <input id=agent value="dev-01">
    <button id=runbtn onclick=runWorker()>Run one work cycle</button>
    <button onclick=resetSandbox() style="color:var(--gold);border-color:#e3e2df;background:#f0f0ef">Reset sandbox (reopen tasks)</button>
    <div style="margin-top:12px" id=result>The worker reads the first open task and its failing test,
    proposes a fix through the live brain, applies it in the sandbox, and the oracle re-scores.
    A patch that breaks tests is auto-reverted. It cannot edit the tests.</div></div></div>
  <div class="card wide"><h2>The code under work — sandbox/calculator.py</h2><pre id=code></pre></div>
  <div class="card wide"><h2>Recent work events</h2><div class=log id=log></div></div>
</main>
<script>
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
async function load(){
  let d; try{ d=await (await fetch('/api/workdata')).json() }catch(e){ return }
  br.textContent=d.brain;
  const w=d.world;
  suite.textContent=`${w.tests_passing}/${w.tests_total}`;
  taskmeta.textContent=`${w.tasks_open} open · ${w.tasks_done} done · progress ${w.progress_pct}%`;
  sbox.textContent=w.sandbox||'unknown';
  sbox.style.color=(w.sandbox||'').startsWith('network-isolated')?'var(--green)':'var(--gold)';
  fill.style.width=w.progress_pct+'%';
  tasks.innerHTML=(d.tasks||[]).map(t=>`<tr><td>${esc(t.title)}</td>
    <td><span class="tag t-${esc(t.status)}">${esc(t.status)}</span></td>
    <td>${esc(t.solved_by||'—')}</td></tr>`).join('')||'<tr><td colspan=3>no tasks</td></tr>';
  code.textContent=d.module;
  log.innerHTML=(d.recent||[]).map(e=>`<div>${esc(e)}</div>`).join('')||'<div>no work yet</div>';
}
async function resetSandbox(){
  const r=await fetch('/api/workreset',{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:'{}'});
  if(r.status===401){const t=prompt('Console token required:');if(t){localStorage.setItem('ctok',t);return resetSandbox()}return}
  result.textContent='sandbox restored — the training tasks are open again.'; load();
}
async function runWorker(){
  runbtn.disabled=true; result.textContent='working… (model call + test run, ~10-30s)';
  try{
    const r=await fetch('/api/work',{method:'POST',headers:{'Content-Type':'application/json','X-Console-Token':localStorage.getItem('ctok')||''},body:JSON.stringify({agent:agent.value})});
    if(r.status===401){const t=prompt('Console token required:');if(t){localStorage.setItem('ctok',t);runbtn.disabled=false;return runWorker()}}
    result.textContent=JSON.stringify(await r.json(),null,2);
  }catch(e){ result.textContent='error: '+e }
  runbtn.disabled=false; load();
}
load(); setInterval(load,4000);
</script>
</html>""", bg="#f2f8f4", panel="#ffffff", line="#dcebe2", ink="#10231a", dim="#56695f", green="#1f7a35")


# ── /flow — how a decision actually travels through the constitution ──────────
#
# Every other page shows WHAT happened. This one shows the PATH: proposed, then
# authorised by policy / board quorum / the human / tacit consent, then carried
# or blocked-and-escalated, then measured. The numbers come from the permanent
# record, so the diagram is the system's own accounting rather than a drawing of
# how we intended it to work.

FLOW_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Decision Flow — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1180px;margin:0 auto;padding:16px;display:grid;gap:16px;grid-template-columns:1fr 1fr}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.wide{grid-column:1/-1}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:8px;align-items:baseline}
.card h2 em{font-style:normal;text-transform:none;color:var(--sub);margin-left:auto;font-size:10px}
.pad{padding:12px 16px}
.body{max-height:420px;overflow:auto}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:2px;background:var(--line)}
.kpi div{background:var(--panel);padding:12px 16px}
.kpi b{display:block;font-size:19px;color:var(--ink);line-height:1.3}
.kpi span{color:var(--dim);font-size:10px;}
.bar{height:26px;display:flex;border-radius:5px;overflow:hidden;background:#f0f0ef;margin:2px 0 8px}
.bar i{display:block;height:100%}
.rowlab{display:flex;gap:8px;font-size:11px;color:var(--dim);align-items:baseline}
.rowlab b{color:var(--ink)}
.rowlab s{margin-left:auto;text-decoration:none;color:var(--dim)}
table{width:100%;border-collapse:collapse}td,th{padding:8px 16px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--dim);font-size:10px;}
td.why{color:var(--blue);white-space:normal}
.alert{padding:12px 16px;border-bottom:1px solid var(--line);color:var(--bad)}
.ok{color:var(--green)}
.note{padding:12px 16px;color:var(--dim);font-size:11px;border-top:1px solid var(--line)}
.empty{padding:16px;color:var(--dim)}
svg text{font:10px ui-monospace,Menlo,monospace}
@media(max-width:900px){main{grid-template-columns:1fr}}
</style>
<header>
  <h1>Decision flow</h1>
  
  <span class=meta>turn <span id=tn>&mdash;</span> &middot; brain: <span id=br>&mdash;</span></span>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<main>
  <div class="card wide"><div id=live></div><div class=kpi id=kpi></div></div>

  <div class=card><h2>Who authorised it <em>share of all recorded decisions</em></h2>
    <div class=pad id=auth></div>
    <div class=note>One population, one denominator: every decision has exactly one
      authority, so these shares total 100%. Reversible bounded work runs on standing
      policy; only powers that could run away are routed to a quorum (Article VIII.2).</div></div>

  <div class=card><h2>Did it finish? <em>measured outcome vs still open</em></h2>
    <div class=pad id=finished></div>
    <div class=pad id=lag style="border-top:1px solid var(--line);color:var(--dim)"></div></div>

  <div class="card wide"><h2>Decisions per turn <em>rate over the recorded history &mdash; taken vs measured</em></h2>
    <div class=pad><svg id=series viewBox="0 0 1100 190" width="100%" role=img
      aria-label="Decisions taken and measured per slice of turns"></svg></div></div>

  <div class=card><h2>The Board's own ledger <em>votes only &mdash; not all decisions</em></h2>
    <div class=pad id=boardrec></div>
    <div class=body id=boardlog style="max-height:190px;border-top:1px solid var(--line)"></div></div>

  <div class=card><h2>Who decides <em>and whose decisions produce a result</em></h2>
    <div class=body id=actors></div></div>

  <div class="card wide"><h2>Recent journeys <em>decision &rarr; authority &rarr; measured outcome</em></h2>
    <div class=body><table><thead><tr><th>Turn</th><th>Actor</th><th>Decision</th><th>Authority</th><th>Reasoning &rarr; outcome</th></tr></thead>
    <tbody id=rows></tbody></table><div class=empty id=empty>No decisions on the record yet.</div></div></div>
</main>
<script>
// Resolve every element explicitly. Implicit id-globals silently vanish when the
// id collides with a Window property (`closed`, `top`, `status`, `name`, `length`),
// and the panel just renders empty with no error. Two bugs here already.
/*PALETTE_JS*/
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'\u2014';
const N=n=>(n||0).toLocaleString();
const SVGNS='http://www.w3.org/2000/svg';
const COL=[C.green,C.gold,C.blue,C.dim,C.bad,'#4a275a'];
function el(t,a,x){const n=document.createElementNS(SVGNS,t);for(const k in a)n.setAttribute(k,a[k]);
  if(x!==undefined)n.textContent=x;return n}

// A stacked share bar. Every segment is a real count over one denominator, and the
// legend prints the count — a proportion nobody can check is decoration.
function shares(host,items,total){
  if(!total){host.innerHTML='<div class=empty style=padding:0>Nothing recorded yet.</div>';return}
  host.innerHTML=`<div class=bar>${items.map((it,i)=>
      `<i style="width:${(100*it.n/total).toFixed(2)}%;background:${it.colour||COL[i%COL.length]}"
          title="${esc(it.label)}: ${N(it.n)}"></i>`).join('')}</div>`+
    items.map((it,i)=>`<div class=rowlab>
      <span style="color:${it.colour||COL[i%COL.length]}">&#9632;</span>
      <b>${esc(it.label)}</b> <span>${N(it.n)}</span>
      <s>${(100*it.n/total).toFixed(1)}%${it.sub?' &middot; '+esc(it.sub):''}</s></div>`).join('');
}

// Grouped bars over turns. Height is the count; the darker overlay is the part that
// reached a measured outcome, so "busy" and "finishing" are visibly different.
function drawSeries(rows){
  const g=document.getElementById('series');g.textContent='';
  if(!rows.length){g.appendChild(el('text',{x:12,y:24,fill:C.dim},
    'No decisions recorded yet — the series appears once the world starts deciding.'));return}
  const W=1100,H=190,PAD=28,BW=Math.max(3,Math.min(46,(W-2*PAD)/rows.length-4));
  const max=Math.max(...rows.map(r=>r.n))||1;
  const y=v=>H-PAD-(H-2*PAD)*(v/max);
  [0,max].forEach(v=>{g.appendChild(el('line',{x1:PAD,y1:y(v),x2:W-PAD,y2:y(v),
    stroke:C.line}));g.appendChild(el('text',{x:4,y:y(v)+4,fill:C.sub},String(v)))});
  rows.forEach((r,i)=>{const x=PAD+i*((W-2*PAD)/rows.length);
    g.appendChild(el('rect',{x,y:y(r.n),width:BW,height:H-PAD-y(r.n),fill:C.open,rx:2}))
      .appendChild(el('title',{},`t${r.turn}: ${r.n} taken`));
    g.appendChild(el('rect',{x,y:y(r.measured),width:BW,height:H-PAD-y(r.measured),
      fill:C.green,rx:2})).appendChild(el('title',{},`t${r.turn}: ${r.measured} measured`));
    if(i%Math.ceil(rows.length/8)===0)
      g.appendChild(el('text',{x,y:H-8,fill:C.sub},'t'+r.turn))});
  g.appendChild(el('text',{x:W-PAD-190,y:16,fill:C.green},'\u25a0 measured'));
  g.appendChild(el('text',{x:W-PAD-90,y:16,fill:C.open},'\u25a0 still open'));
}

async function tick(){
  let d; try{ d=await (await fetch('/api/flowdata')).json() }catch(e){ return }
  const s=d.stats, br_=d.board_record, lg=d.lag;
  $('tn').textContent=N(d.turn); $('br').textContent=d.brain;

  const bits=[];
  if(d.stall)bits.push(`<div class=alert><i class="ic ic-warn"></i>Stalled (Article IX) &mdash; ${esc(d.stall)}</div>`);
  if(d.gate){const g=d.gate;
    bits.push(`<div class=alert><span class=gatemark>gate</span>At the gate &mdash; ${esc(g.action||g.uid||'a decision')} awaiting a human`+
      (g.waited_turns!==undefined?` &middot; waited ${g.waited_turns} turns`:'')+
      ` &middot; tacit consent after ${Math.round(d.tacit_after_s/60)} min (Article IV.7)</div>`)}
  if(!bits.length)bits.push('<div class="alert ok">&#10003; Nothing waiting at the gate; no stall declared.</div>');
  $('live').innerHTML=bits.join('');

  const openN=Math.max(0,s.proposed-s.measured);
  $('kpi').innerHTML=[
    ['decisions recorded',N(s.proposed),'each with a stated why'],
    ['measured',N(s.measured),`${Math.round(100*s.measured/Math.max(1,s.proposed))}% reached an outcome`],
    ['board votes',N(br_.votes),`${br_.block_pct}% blocked`],
    ['gate pauses',N(s.gated),'irreversible, held for a human'],
    ['escalations',N(s.escalated),'Article VIII.4 / IX'],
    ['median lag',lg.n?`${lg.p50}t`:'\u2014',lg.n?`p90 ${lg.p90}t \u00b7 ${lg.same_turn_pct}% same turn`:'no linked effects yet'],
  ].map(([k,v,sub])=>`<div><span>${k}</span><b>${v}</b><span>${esc(sub)}</span></div>`).join('');

  shares($('auth'),(d.authorities||[]).map(a=>({label:a.authority,n:a.n,
    sub:`${a.measured_pct}% measured`})),s.proposed);

  shares($('finished'),[{label:'measured outcome',n:s.measured,colour:C.green},
                 {label:'still open',n:openN,colour:C.dim}],s.proposed);
  $('lag').innerHTML=lg.n?`Effect lag over ${N(lg.n)} linked decisions &mdash; median
      <b style="color:var(--ink)">${lg.p50}</b> turns, p90 <b style="color:var(--ink)">${lg.p90}</b>,
      worst ${lg.max}. ${lg.same_turn_pct}% land in the same turn they were taken.`
    :'No decision has been linked to the event it produced yet, so lag cannot be measured.';

  drawSeries(d.series||[]);

  if(br_.votes){
    shares($('boardrec'),[{label:'carried (quorum reached)',n:br_.carried,colour:C.green},
                     {label:'blocked (power withheld)',n:br_.blocked,colour:C.bad}],br_.votes);
  }else{
    $('boardrec').innerHTML='<div class=empty style=padding:0>The board has taken no votes yet.</div>';
  }
  if(br_.votes)$('boardrec').insertAdjacentHTML('beforeend',
    `<div style="color:var(--dim);font-size:11px;margin-top:8px">Quorum ${d.board.quorum} of
     ${d.board.governors.length} &middot; ${esc(d.board.governors.join(', '))}.
     A block is not a dead end: Article VIII.4 requires it be reported once, and
     ${N(d.stats.escalated)} escalation${d.stats.escalated===1?' has':'s have'} been raised.</div>`);
  $('boardlog').innerHTML=(br_.recent||[]).map(n=>
    `<div style="padding:8px 16px;border-bottom:1px solid var(--line);color:${/BLOCKED/.test(n)?C.bad:C.green}">${esc(n)}</div>`).join('')
    ||'<div class=empty>No votes on the record.</div>';

  const acts=d.actors||[];
  $('actors').innerHTML=acts.length?acts.map(a=>`<div style="padding:8px 16px;border-bottom:1px solid var(--line)">
      <div class=rowlab><b>${esc(a.actor)}</b><span>${N(a.n)} decisions</span>
        <s>${a.measured_pct}% measured</s></div>
      <div class=bar style="height:6px;margin:4px 0 0"><i style="width:${a.measured_pct}%;background:#599933"></i></div>
    </div>`).join('') : '<div class=empty>Nobody has decided anything yet.</div>';

  const js=d.journeys||[];
  $('empty').style.display=js.length?'none':'block';
  $('rows').innerHTML=js.map(r=>`<tr><td>t${N(r.turn)}<div style="color:var(--dim);font-size:10px;white-space:nowrap">${when(r.ts)}</div></td>
    <td>${esc(r.actor)}</td><td>${esc(r.decision)}</td>
    <td style="color:var(--gold)">${esc(r.authorized_by||'\u2014')}</td>
    <td class=why>${esc(r.why)}${r.outcome?`<div class=ok>&rArr; ${esc(r.outcome)}</div>`
      :'<div style="color:var(--dim);font-size:11px">&rArr; outcome not yet measured</div>'}</td></tr>`).join('');
}
tick(); setInterval(tick,4000);
</script>
</html>""")


import models_page as _models_page                     # noqa: E402
import improve_page as _improve_page                   # noqa: E402
import research_page as _research_page                 # noqa: E402
import utopia_page as _utopia_page                     # noqa: E402
import admin_page as _admin_page                       # noqa: E402
ADMIN_PAGE = _page(_admin_page.PAGE)
UTOPIA_PAGE = _page(_utopia_page.PAGE)
RESEARCH_PAGE = _page(_research_page.PAGE)
import apps_page as _apps_page                         # noqa: E402
APPS_PAGE = _page(_apps_page.PAGE)
MODELS_PAGE = _page(_models_page.PAGE)
IMPROVE_PAGE = _page(_improve_page.PAGE)

COMMS_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Conversations — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1180px;margin:0 auto;padding:16px;display:grid;gap:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:8px;align-items:baseline}
.card h2 em{font-style:normal;text-transform:none;color:var(--sub);margin-left:auto;font-size:10px}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:2px;background:var(--line)}
.kpi div{background:var(--panel);padding:12px 16px}
.kpi b{display:block;font-size:19px;line-height:1.3}
.kpi span{color:var(--dim);font-size:10px;}
.note{padding:12px 16px;color:var(--dim);font-size:11px;border-top:1px solid var(--line)}
.empty{padding:16px;color:var(--dim)}
.filters{display:flex;gap:8px;flex-wrap:wrap;padding:12px 16px;border-bottom:1px solid var(--line)}
.ghost{background:#f0f0ef;border:1px solid var(--line);color:var(--dim);border-radius:5px;
  padding:2px 12px;font:11px ui-monospace,Menlo,monospace;cursor:pointer}
.ghost:hover{border-color:var(--gold);color:var(--gold)}
.ghost[aria-pressed=true]{border-color:var(--gold);color:var(--gold);background:#eeedec}
details{border-bottom:1px solid var(--line)}
details[open]{background:#241a0f55}
summary{padding:8px 16px;cursor:pointer;display:flex;gap:12px;align-items:baseline;flex-wrap:wrap;list-style:none}
summary::-webkit-details-marker{display:none}
summary:hover{background:#f0f0ef}
.who{color:var(--gold);font-weight:500}
.snip{color:var(--sub);flex:1 1 260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.when{color:var(--dim);font-size:11px}
.tag{border-radius:4px;padding:0 8px;font-size:10px;
  border:1px solid currentColor;white-space:nowrap}
.o-unanswered{color:var(--bad)}.o-failed{color:var(--bad)}
.o-answered{color:var(--green)}.o-acted{color:var(--green)}.o-oneway{color:var(--dim)}
.hop{color:var(--dim);font-size:11px;white-space:nowrap}
.hop.deep{color:var(--gold)}
.turn{padding:8px 16px 8px 32px;border-top:1px dotted var(--line);display:flex;gap:8px;align-items:baseline}
.turn .i{font-size:10px;width:64px;flex:none;color:var(--dim)}
.turn .i.request{color:var(--gold)}.turn .i.response,.turn .i.ack{color:var(--green)}
.turn .i.error{color:var(--bad)}
.turn .t{flex:1;min-width:0;overflow-wrap:anywhere}
.turn .n{color:var(--dim);font-size:11px;white-space:nowrap}
</style>
<header><h1>Conversations</h1>
  
  
  <span class=meta id=meta>loading&hellip;</span></header>
<main>
  <div class=card><h2>The exchange, not the stream <em id=ceil></em></h2>
    <div class=kpi id=kpi></div>
    <div class=note id=lede></div></div>
  <div class=card><h2>Recent exchanges <em>worst outcome first, then newest</em></h2>
    <div class=filters id=filters></div>
    <div id=rows><div class=empty>loading&hellip;</div></div></div>
</main>
<script>
/*PALETTE_JS*/
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const ago=t=>{const s=Math.max(0,Date.now()/1000-t);
  return s<60?Math.round(s)+'s':s<3600?Math.round(s/60)+'m':s<86400?Math.round(s/3600)+'h':Math.round(s/86400)+'d'};
const CLS={'unanswered':'o-unanswered','failed':'o-failed','answered':'o-answered',
           'acted on':'o-acted','one-way':'o-oneway'};
let ALL=[], FILTER='all', CEIL=0;

function turns(c){
  return (c.turns||[]).map(m=>`<div class=turn>
    <span class="i ${esc(m.intent)}">${esc(m.intent)}</span>
    <span class=t><b>${esc(m.from)}</b>${m.to?' &rarr; '+esc(m.to):''} &mdash; ${esc(m.body)}</span>
    <span class=n>h${m.hops}</span></div>`).join('');
}
function draw(){
  const rows=document.getElementById('rows');
  const shown=ALL.filter(c=>FILTER==='all'||c.outcome===FILTER);
  if(!shown.length){rows.innerHTML='<div class=empty>No exchange matches this filter yet.</div>';return}
  rows.innerHTML=shown.map(c=>`<details data-conv="${esc(c.conv)}">
    <summary>
      <span class="tag ${CLS[c.outcome]||''}">${esc(c.outcome)}</span>
      <span class=who>${(c.who||[]).map(esc).join(' &rarr; ')}</span>
      <span class=snip>${esc(c.opener)}</span>
      <span class="hop${c.hops>=Math.ceil((c.ceiling||CEIL)*0.75)?' deep':''}">${c.msgs} msg &middot; ${c.hops}/${c.ceiling||CEIL} hops</span>
      <span class=when>${ago(c.last)} ago</span>
    </summary><div class=body></div></details>`).join('');
  rows.querySelectorAll('details').forEach(d=>d.addEventListener('toggle',async()=>{
    if(!d.open||d.dataset.done)return; d.dataset.done='1';
    const b=d.querySelector('.body'); b.innerHTML='<div class=empty>reading&hellip;</div>';
    try{ const c=await (await fetch('/api/conversation?c='+encodeURIComponent(d.dataset.conv))).json();
         b.innerHTML=turns(c)||'<div class=empty>no turns recorded</div>' }
    catch(e){ b.innerHTML='<div class=empty>could not read this exchange</div>' }
  }));
}
async function load(){
  let d; try{ d=await (await fetch('/api/commsdata')).json() }catch(e){ return }
  document.getElementById('meta').textContent=
    'turn '+d.turn+' \u00b7 '+(d.enabled?'envelope active':'envelope unavailable \u2014 transcript only');
  const s=d.stats||{};
  CEIL=s.ceiling||0;
  document.getElementById('ceil').textContent='hop ceiling '+(s.ceiling||0);
  document.getElementById('kpi').innerHTML=
    [['exchanges',s.convs,''],['unanswered requests',s.unanswered,s.unanswered?'o-unanswered':''],
     ['failed',s.failed,s.failed?'o-failed':''],['answered',s.answered,s.answered?'o-answered':''],
     ['deepest exchange',(s.max_hops||0)+'/'+(s.ceiling||0),s.at_ceiling?'o-unanswered':''],
     ['refused by ceiling',s.refused,s.refused?'o-unanswered':'']]
    .map(([k,v,cl])=>`<div><b class="${cl}">${v||0}</b><span>${k}</span></div>`).join('');
  document.getElementById('lede').innerHTML=
    'Every message declares an intent and joins a conversation, so an exchange can be read as a '+
    'whole: who asked, who answered, how far it ran. <b>Unanswered</b> is a request nobody replied '+
    'to &mdash; the second law (no indefinite inaction without an escalation) applied to agent '+
    'traffic instead of only to the human gate. A reply past hop '+(s.ceiling||0)+' is refused, and '+
    'an error may not answer an error.';
  ALL=d.conversations||[];
  const counts={}; ALL.forEach(c=>counts[c.outcome]=(counts[c.outcome]||0)+1);
  document.getElementById('filters').innerHTML=
    [['all',ALL.length]].concat(Object.keys(counts).sort().map(k=>[k,counts[k]]))
    .map(([k,n])=>`<button class=ghost data-f="${esc(k)}" aria-pressed="${k===FILTER}">${esc(k)} ${n}</button>`).join('');
  document.getElementById('filters').querySelectorAll('button').forEach(b=>
    b.onclick=()=>{FILTER=b.dataset.f;
      document.getElementById('filters').querySelectorAll('button').forEach(x=>
        x.setAttribute('aria-pressed',x.dataset.f===FILTER)); draw()});
  draw();
}
load(); setInterval(load, 12000);
</script>
</html>""")


NETWORK_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>Communication Network — The Governor</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:12px;align-items:center;flex-wrap:wrap;background:#f0f0ef}
h1{font-size:15px;margin:0;}a{color:var(--gold);text-decoration:none}
.meta{color:var(--dim);font-size:12px;margin-left:auto}
main{max-width:1180px;margin:0 auto;padding:16px;display:grid;gap:16px;grid-template-columns:1fr 1fr}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.wide{grid-column:1/-1}
.card h2{font-size:11px;color:var(--dim);margin:0;padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:8px;align-items:baseline}
.card h2 em{font-style:normal;text-transform:none;color:var(--sub);margin-left:auto;font-size:10px}
.pad{padding:12px 16px}
.body{max-height:400px;overflow:auto}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(120px,1fr));gap:2px;background:var(--line)}
.kpi div{background:var(--panel);padding:12px 16px}
.kpi b{display:block;font-size:19px;line-height:1.3}
.kpi span{color:var(--dim);font-size:10px;}
.row{padding:8px 16px;border-bottom:1px solid var(--line)}
.row b{color:var(--gold)}.row .m{color:var(--dim);font-size:11px}
.bar{height:6px;border-radius:3px;background:#f0f0ef;overflow:hidden;margin-top:4px}
.bar i{display:block;height:100%;background:var(--gold)}
.legend{display:flex;gap:16px;flex-wrap:wrap;padding:12px 16px;color:var(--dim);font-size:11px;border-top:1px solid var(--line)}
.note{padding:12px 16px;color:var(--dim);font-size:11px;border-top:1px solid var(--line)}
.empty{padding:16px;color:var(--dim)}
svg text{font:10px ui-monospace,Menlo,monospace}
#tip{position:fixed;pointer-events:none;background:#f0f0ef;border:1px solid var(--gold);border-radius:6px;
  padding:8px 8px;font-size:11px;max-width:330px;display:none;z-index:50}
.ghost{background:#f0f0ef;border:1px solid var(--line);color:var(--gold);border-radius:5px;
  padding:2px 8px;font:11px ui-monospace,Menlo,monospace;cursor:pointer;text-transform:none}
.ghost:hover{border-color:var(--gold)}
/* Expanded: the graph owns the window. Everything else stays in the DOM, so the
   page keeps working and Escape puts it straight back. */
#graphcard.expanded{position:fixed;inset:10px;z-index:60;overflow:auto;
  box-shadow:0 0 0 100vmax rgba(255,255,255,0.86)}
#graphcard.expanded #net{height:auto}
#graphcard.expanded .note{display:none}
@media(max-width:900px){main{grid-template-columns:1fr}}
</style>
<header>
  <h1>Communication network</h1>
  
  <span class=meta>turn <span id=tn>&mdash;</span> &middot; brain: <span id=br>&mdash;</span></span>
</header>
<div id=ldr style="position:fixed;inset:0;z-index:99;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:var(--bg)">
  <div style="color:var(--dim);font-size:12px">Loading</div>
</div>
<script>(function(){const of=window.fetch;window.fetch=async(...a)=>{const r=await of(...a);if(r&&r.ok){const l=document.getElementById('ldr');if(l)l.remove();window.fetch=of}return r}})()</script>
<div id=tip></div>
<main>
  <div class="card wide"><div class=kpi id=kpi></div></div>

  <div class="card wide" id=graphcard><h2>Who talks to whom
      <button id=expandbtn class=ghost onclick="expand()">&#10530; expand</button>
      <em>ring ordered by influence &mdash; most-heard first, clockwise</em></h2>
    <svg id=net viewBox="0 0 900 560" width="100%" role=img
      aria-label="Agents ringed by influence; offices at the centre; arrows run from sender to recipient; edge brightness is the share the listener acted on"></svg>
    <div class=legend>
      <span>&#9679; radius = messages in the last hour &mdash; it shrinks when they stop</span>
      <span>centre = standing offices (no roster seat)</span>
      <span>&#10230; arrow = sender to recipient</span>
      <span>line width = messages</span>
      <span style="color:var(--gold)">brightness = share the listener ACTED on</span>
      <span>&#8226; dot = message in the last hour</span>
      <span>click a node to isolate its conversations</span>
    </div>
    <div class=note><b>What this can and cannot show.</b> Peer coordination is routed
      most-senior &rarr; rotating-junior by policy, so the shape is largely by design.
      The earned signal is brightness: an edge lights only when the receiver changed
      what they were gathering because of the message &mdash; the event that pays both.
      Offices broadcast advice we do not yet measure compliance with, so their edges
      stay dim by construction, not by failure.</div></div>

  <div class=card><h2>Addressed messages per hour <em>and how many landed</em></h2>
    <div class=pad><svg id=series viewBox="0 0 560 170" width="100%" role=img
      aria-label="Messages per hour, heard versus unheard"></svg></div></div>

  <div class=card><h2>Most heard <em>influence, not volume</em></h2>
    <div class=body id=heard></div></div>

  <div class=card><h2>Strongest edges <em>ranked by tips acted on</em></h2>
    <div class=body id=edges></div></div>

  <div class=card><h2>Latest addressed messages</h2>
    <div class=body id=recent></div></div>
</main>
<script>
// Resolve every element explicitly — see the note on the flow page: an id that
// collides with a Window property never becomes a global and fails silently.
/*PALETTE_JS*/
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const when=t=>t?new Date(t*1000).toLocaleString([],{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'\u2014';
const N=n=>(n||0).toLocaleString();
const SVGNS='http://www.w3.org/2000/svg';
// Geometry is recomputed on every render so the graph can be EXPANDED: the
// viewBox grows, the ring grows with it, and nothing is hard-coded to one size.
let VB={w:900,h:560}, CX=450, CY=280, R=205;
const STILL=matchMedia('(prefers-reduced-motion: reduce)').matches;
let POS={},RAD={},PULSES=[],RAF=null,FOCUS=null,LAST=null;
// RAD is where each node is drawn RIGHT NOW; TGT is where the data says it belongs.
// Keeping them apart is what lets a node visibly swell as traffic arrives and settle
// back when it stops — a single value would simply snap between polls.
let TGT={},NODE_EL={},LABEL_EL={};
const RMIN=6, RMAX=26, EASE=0.055;
function el(t,a,x){const n=document.createElementNS(SVGNS,t);for(const k in a)n.setAttribute(k,a[k]);
  if(x!==undefined)n.textContent=x;return n}
function showTip(e,h){const t=$('tip');t.innerHTML=h;t.style.display='block';
  t.style.left=Math.min(innerWidth-340,e.clientX+14)+'px';
  t.style.top=Math.min(innerHeight-130,e.clientY+14)+'px'}
function hideTip(){$('tip').style.display='none'}

// Bow each edge PERPENDICULAR to its own chord, with the side chosen by the pair's
// alphabetical order. A->B and B->A therefore curve opposite ways instead of lying
// exactly on top of each other, which is what hid half the conversations.
function ctrl(a,b,from,to){
  const mx=(a.x+b.x)/2, my=(a.y+b.y)/2;
  const dx=b.x-a.x, dy=b.y-a.y, len=Math.hypot(dx,dy)||1;
  const side=(from<to)?1:-1, bow=Math.min(95,len*0.20)*side;
  return {x:mx-(dy/len)*bow, y:my+(dx/len)*bow};
}
function at(a,c,b,t){const u=1-t;
  return {x:u*u*a.x+2*u*t*c.x+t*t*b.x, y:u*u*a.y+2*u*t*c.y+t*t*b.y}}
// Trim the curve to the rim of each circle (plus room for the arrowhead) so a line
// is never swallowed by the node it points at.
function trim(a,c,b,ra,rb){
  const t0=Math.hypot(c.x-a.x,c.y-a.y)||1, t1=Math.hypot(b.x-c.x,b.y-c.y)||1;
  return {a:{x:a.x+(c.x-a.x)/t0*ra, y:a.y+(c.y-a.y)/t0*ra},
          b:{x:b.x-(b.x-c.x)/t1*rb, y:b.y-(b.y-c.y)/t1*rb}};
}

function render(d){
  LAST=d;
  const svg=$('net');svg.textContent='';
  svg.setAttribute('viewBox',`0 0 ${VB.w} ${VB.h}`);
  CX=VB.w/2; CY=VB.h/2; R=Math.min(VB.w,VB.h)*0.37;
  const big=VB.w>1000;
  const nodes=(d.nodes||[]).slice(), edges=(d.edges||[]);
  if(!nodes.length){svg.appendChild(el('text',{x:20,y:40,fill:C.dim},
    'No agents on the roster yet.'));return}

  // Influence decides the LAYOUT, not the roster's arbitrary order: rank each
  // agent by tips it acted on, then place them clockwise from the top.
  const inb={},outb={};
  edges.forEach(e=>{const r=inb[e.to]=inb[e.to]||{heard:0,msgs:0};
    r.heard+=e.followed; r.msgs+=e.msgs;
    const o=outb[e.from]=outb[e.from]||{heard:0,msgs:0};
    o.heard+=e.followed; o.msgs+=e.msgs});
  const offices=nodes.filter(n=>n.role==='office');
  const ring=nodes.filter(n=>n.role!=='office').sort((a,b)=>
    ((inb[b.id]||{}).heard||0)-((inb[a.id]||{}).heard||0) ||
    ((inb[b.id]||{}).msgs||0)-((inb[a.id]||{}).msgs||0) ||
    b.contribution-a.contribution);
  // Size is RECENT traffic, not lifetime contribution. An agent swells while it is
  // being talked to and settles back when it is not; a node that never shrinks
  // cannot tell you who matters now, only who once did. Offices are sized by what
  // they SEND, because an office almost never receives.
  const act=d.activity||{inbound:{},outbound:{},window_min:60};
  const load=n=>(n.role==='office'?(act.outbound||{})[n.id]:(act.inbound||{})[n.id])||0;
  const maxL=Math.max(1,...nodes.map(load));
  POS={};TGT={};NODE_EL={};LABEL_EL={};
  ring.forEach((n,i)=>{const th=(i/ring.length)*Math.PI*2-Math.PI/2;
    POS[n.id]={x:CX+R*Math.cos(th),y:CY+R*Math.sin(th),n}});
  offices.forEach((n,i)=>{const th=(i/Math.max(1,offices.length))*Math.PI*2-Math.PI/2;
    const r=offices.length>1?R*0.28:0;
    POS[n.id]={x:CX+r*Math.cos(th),y:CY+r*Math.sin(th),n,office:true}});
  nodes.forEach(n=>{
    const base=big?RMIN+2:RMIN, span=(big?RMAX:RMAX-6)-base;
    TGT[n.id]=base+span*Math.sqrt(load(n)/maxL);
    if(RAD[n.id]===undefined)RAD[n.id]=TGT[n.id];   // first sight: no phantom growth
  });
  Object.keys(RAD).forEach(k=>{if(!(k in TGT))delete RAD[k]});

  // One arrowhead marker per colour, so DIRECTION is readable without hovering.
  // Who advises whom is the first question anyone asks of a graph like this.
  const defs=el('defs',{});svg.appendChild(defs);
  [['ah-heard',C.gold],['ah-cold',C.cold]].forEach(([id,col])=>{
    // markerUnits defaults to strokeWidth, which gave a 9px line a 54px arrowhead.
    // Fix the head in user space so direction reads the same on every edge.
    const m=el('marker',{id,viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:15,
      markerHeight:15,markerUnits:'userSpaceOnUse',orient:'auto-start-reverse'});
    m.appendChild(el('path',{d:'M0,1 L10,5 L0,9 z',fill:col}));
    defs.appendChild(m)});

  const gE=el('g',{});svg.appendChild(gE);
  const maxM=Math.max(1,...edges.map(e=>e.msgs));
  const drawn=edges.filter(e=>POS[e.from]&&POS[e.to]);
  drawn.forEach(e=>{
    const A=POS[e.from],B=POS[e.to],c=ctrl(A,B,e.from,e.to);
    const w=Math.max(1.4,Math.min(9,1.4+7.6*e.msgs/maxM));
    const t=trim(A,c,B,RAD[e.from]+2,RAD[e.to]+4+w);
    const heard=e.followed/Math.max(1,e.msgs);
    const dim=FOCUS&&e.from!==FOCUS&&e.to!==FOCUS;
    const p=el('path',{d:`M${t.a.x},${t.a.y} Q${c.x},${c.y} ${t.b.x},${t.b.y}`,fill:'none',
      stroke:e.followed?C.gold:C.cold,'stroke-width':w,
      'marker-end':`url(#${e.followed?'ah-heard':'ah-cold'})`,
      'stroke-opacity':(dim?0.07:(0.34+0.56*heard)).toFixed(2),'stroke-linecap':'round'});
    p.addEventListener('mousemove',ev=>showTip(ev,
      `<b>${esc(e.from)} &rarr; ${esc(e.to)}</b><br>${N(e.msgs)} message${e.msgs===1?'':'s'}<br>`+
      `<span style="color:var(--gold)">${N(e.followed)} acted on</span> &middot; ${Math.round(heard*100)}% heard`));
    p.addEventListener('mouseleave',hideTip);
    gE.appendChild(p);
    // Expanded, there is room to print the traffic outright, so the reader does
    // not have to hover every line to read the graph.
    // Sit the label just off the curve on its bowed side, so it never lands on the
    // node captions at the ends. Skip edges too short to hold one legibly.
    const chord=Math.hypot(t.b.x-t.a.x,t.b.y-t.a.y);
    if(big&&!dim&&chord>90){
      const q=at(t.a,c,t.b,0.5), m={x:(t.a.x+t.b.x)/2,y:(t.a.y+t.b.y)/2};
      const off=Math.hypot(q.x-m.x,q.y-m.y)||1;
      const lx=q.x+(q.x-m.x)/off*12, ly=q.y+(q.y-m.y)/off*12+4;
      // Never print a count on top of a node or its caption — an unreadable
      // number is worse than none, because it implies the chart is crowded when
      // it is only badly placed.
      const clash=Object.keys(POS).some(k=>
        Math.hypot(POS[k].x-lx,POS[k].y-ly)<RAD[k]+34);
      if(!clash)gE.appendChild(el('text',{x:lx,y:ly,
        fill:e.followed?C.gold:C.sub,'text-anchor':'middle','font-size':11},
        `${e.followed}/${e.msgs}`))}
  });
  const gP=el('g',{id:'pulses'});svg.appendChild(gP);

  const gN=el('g',{});svg.appendChild(gN);
  nodes.forEach(n=>{const p=POS[n.id];if(!p)return;
    const st=inb[n.id]||{heard:0,msgs:0}, so=outb[n.id]||{heard:0,msgs:0};
    const r=RAD[n.id];
    const dim=FOCUS&&FOCUS!==n.id&&!drawn.some(e=>
      (e.from===FOCUS&&e.to===n.id)||(e.to===FOCUS&&e.from===n.id));
    const col=p.office?C.blue:n.alive?(n.tier>=2?C.gold:C.green):'#dcdbda';
    const g=el('g',{opacity:dim?0.2:1});
    const halo=p.office?el('circle',{cx:p.x,cy:p.y,r:r+7,fill:'none',
      stroke:C.blue,'stroke-opacity':0.3,'stroke-dasharray':'3 3'}):null;
    if(halo)g.appendChild(halo);
    const dot=el('circle',{cx:p.x,cy:p.y,r,fill:col,'fill-opacity':n.alive?0.85:0.3,
      stroke:n.alive?col:C.line,'stroke-width':1.5});
    g.appendChild(dot);
    const out=p.x>CX;
    const lab=el('text',{x:p.x+(p.office?0:(out?r+6:-(r+6))),
      y:p.y+(p.office?r+15:4),fill:n.alive?C.ink:'#7b6546','font-size':big?13:11,
      'text-anchor':p.office?'middle':(out?'start':'end')},n.id);
    g.appendChild(lab);
    // Hold the pieces whose geometry follows the radius, so the animation loop can
    // resize them in place rather than waiting for the next four-second poll.
    NODE_EL[n.id]={dot,halo,office:p.office,out,x:p.x,y:p.y};
    LABEL_EL[n.id]=[lab];
    // An office almost never RECEIVES, so "0/0 heard" under it would be noise
    // dressed as data. Report what each node actually does: offices are judged on
    // whether their advice was heeded, agents on what they acted upon.
    if(big){const sub=el('text',{x:p.x+(p.office?0:(out?r+6:-(r+6))),
      y:p.y+(p.office?r+30:19),fill:C.sub,'font-size':10,
      'text-anchor':p.office?'middle':(out?'start':'end')},
      p.office?`${so.heard}/${so.msgs} heeded`:`${st.heard}/${st.msgs} heard`);
      g.appendChild(sub); LABEL_EL[n.id].push(sub);}
    g.style.cursor='pointer';
    g.addEventListener('mousemove',ev=>showTip(ev,
      `<b>${esc(n.id)}</b><br>${esc(n.role)}${p.office?'':' &middot; tier '+n.tier}<br>`+
      (p.office?'standing office &middot; no roster seat'
              :`contribution ${N(n.contribution)}<br>${n.alive?esc(n.status):'retired'}`)+
      `<br><span style="color:var(--sub)">size: ${N(load(n))} ${p.office?'sent':'received'} `+
      `in the last ${act.window_min}m</span>`+
      `<br>received ${N(st.msgs)}, acted on <span style="color:var(--gold)">${N(st.heard)}</span>`+
      `<br>sent ${N(so.msgs)}, heeded <span style="color:var(--gold)">${N(so.heard)}</span>`+
      `<br><span style="color:var(--sub)">click to isolate</span>`));
    g.addEventListener('mouseleave',hideTip);
    // Click to isolate: in a busy graph the only way to read one agent's
    // conversations is to mute everyone else's.
    g.addEventListener('click',()=>{FOCUS=(FOCUS===n.id)?null:n.id;render(LAST)});
    gN.appendChild(g)});

  if(FOCUS)svg.appendChild(el('text',{x:14,y:VB.h-12,fill:C.gold,'font-size':12},
    `isolating ${FOCUS} — click it again, or press Esc, to show everyone`));

  const hour=Date.now()/1000-3600;
  PULSES=(d.recent||[]).filter(m=>POS[m.from]&&POS[m.to]&&(m.ts||0)>hour)
    .slice(0,16).map((m,i)=>({from:m.from,to:m.to,t:-(i*0.06),followed:m.followed}));
  // Motion is an enhancement, never the only carrier of meaning. Readers who ask
  // for reduced motion get the same information as static marks at the midpoint
  // of each edge — nothing is lost, nothing moves.
  if(STILL){
    easeSizes();                       // correct size, arrived at instantly
    PULSES.forEach(p=>{const a=POS[p.from],b=POS[p.to];if(!a||!b)return;
      const q=at(a,ctrl(a,b,p.from,p.to),b,0.5);
      gP.appendChild(el('circle',{cx:q.x,cy:q.y,r:p.followed?4:2.6,
        fill:p.followed?C.gold:C.blue,'fill-opacity':0.9}))});
    return;
  }
  if(!RAF)RAF=requestAnimationFrame(step);
}
// Ease each node toward the size its recent traffic deserves. Growth and shrink are
// the same motion in opposite directions, so a node that goes quiet visibly settles
// rather than vanishing at the next poll.
function easeSizes(){
  let moved=false;
  for(const id in TGT){
    const cur=RAD[id], tgt=TGT[id], e=NODE_EL[id];
    if(cur===undefined||!e)continue;
    const next=STILL?tgt:cur+(tgt-cur)*EASE;
    if(Math.abs(tgt-cur)<0.05){RAD[id]=tgt}else{RAD[id]=next;moved=true}
    const r=RAD[id];
    e.dot.setAttribute('r',r.toFixed(2));
    if(e.halo)e.halo.setAttribute('r',(r+7).toFixed(2));
    (LABEL_EL[id]||[]).forEach((t,i)=>{
      if(e.office){t.setAttribute('y',(e.y+r+(i?30:15)).toFixed(2))}
      else{t.setAttribute('x',(e.x+(e.out?r+6:-(r+6))).toFixed(2))}
    });
  }
  return moved;
}

function step(){
  easeSizes();
  const g=$('pulses');
  if(g){g.textContent='';
    PULSES.forEach(p=>{p.t+=0.006; if(p.t>1.2)p.t=-0.1;
      if(p.t<0||p.t>1)return;
      const a=POS[p.from],b=POS[p.to];if(!a||!b)return;
      const q=at(a,ctrl(a,b,p.from,p.to),b,p.t);
      g.appendChild(el('circle',{cx:q.x,cy:q.y,r:p.followed?4:2.6,
        fill:p.followed?C.gold:C.blue,'fill-opacity':0.9}))})}
  RAF=requestAnimationFrame(step);
}

// Expand: the graph takes the whole window, the ring grows into it, and every edge
// and node gains a printed count. A network you cannot enlarge is a network you
// cannot read the moment it has more than a handful of members.
function expand(){
  const on=$('graphcard').classList.toggle('expanded');
  VB=on?{w:Math.max(1100,Math.min(1900,innerWidth-56)),
         h:Math.max(680,innerHeight-210)}:{w:900,h:560};
  $('expandbtn').textContent=on?'✕ collapse':'⤡ expand';
  document.body.style.overflow=on?'hidden':'';
  if(LAST)render(LAST);
}
addEventListener('keydown',e=>{
  if(e.key!=='Escape')return;
  if(FOCUS){FOCUS=null;if(LAST)render(LAST);return}
  if($('graphcard').classList.contains('expanded'))expand();
});

function drawSeries(rows){
  const g=document.getElementById('series');g.textContent='';
  if(!rows.length){g.appendChild(el('text',{x:12,y:24,fill:C.dim},
    'No addressed messages in the last 24 hours.'));return}
  const r2=rows.slice().sort((a,b)=>b.hours_ago-a.hours_ago);
  const W=560,H=170,PAD=26,BW=Math.max(3,(W-2*PAD)/r2.length-3);
  const max=Math.max(...r2.map(r=>r.n))||1;
  const y=v=>H-PAD-(H-2*PAD)*(v/max);
  [0,max].forEach(v=>{g.appendChild(el('line',{x1:PAD,y1:y(v),x2:W-PAD,y2:y(v),stroke:C.line}));
    g.appendChild(el('text',{x:4,y:y(v)+4,fill:C.sub},String(v)))});
  r2.forEach((r,i)=>{const x=PAD+i*((W-2*PAD)/r2.length);
    g.appendChild(el('rect',{x,y:y(r.n),width:BW,height:H-PAD-y(r.n),fill:C.cold,rx:2}))
      .appendChild(el('title',{},`${r.hours_ago}h ago: ${r.n} sent`));
    g.appendChild(el('rect',{x,y:y(r.heard),width:BW,height:H-PAD-y(r.heard),fill:C.gold,rx:2}))
      .appendChild(el('title',{},`${r.hours_ago}h ago: ${r.heard} acted on`))});
  g.appendChild(el('text',{x:PAD,y:H-8,fill:C.sub},'24h ago'));
  g.appendChild(el('text',{x:W-PAD-20,y:H-8,fill:C.sub},'now'));
  g.appendChild(el('text',{x:W-PAD-150,y:16,fill:C.gold},'\u25a0 acted on'));
  g.appendChild(el('text',{x:W-PAD-60,y:16,fill:C.cold},'\u25a0 ignored'));
}

async function tick(){
  let d; try{ d=await (await fetch('/api/netdata')).json() }catch(e){ return }
  const T=d.totals||{addressed:0,heard:0,heard_pct:0,broadcast:0,pairs:0};
  $('tn').textContent=N(d.turn); $('br').textContent=d.brain;
  const eds=(d.edges||[]).slice().sort((a,b)=>b.followed-a.followed||b.msgs-a.msgs);
  const best=eds[0], worst=eds.filter(e=>!e.followed).sort((a,b)=>b.msgs-a.msgs)[0];
  $('kpi').innerHTML=[
    ['addressed messages',N(T.addressed),'sent to a named agent'],
    ['acted on',N(T.heard),`${T.heard_pct}% of everything addressed`],
    ['broadcast',N(T.broadcast),'to a room, not a person'],
    ['active pairs',N(T.pairs),'edges on the record'],
    ['strongest edge',best?`${best.from} &rarr; ${best.to}`:'\u2014',
      best?`${best.followed} of ${best.msgs} acted on`:'nothing yet'],
    ['most ignored',worst?`${worst.from} &rarr; ${worst.to}`:'\u2014',
      worst?`${worst.msgs} sent, none acted on`:'nothing ignored'],
  ].map(([k,v,s])=>`<div><span>${k}</span><b style="font-size:${String(v).length>12?'13px':'19px'}">${v}</b><span>${esc(s)}</span></div>`).join('');

  render(d);
  drawSeries(d.series||[]);

  const byWho={};
  (d.edges||[]).forEach(e=>{byWho[e.to]=byWho[e.to]||{id:e.to,heard:0,msgs:0};
    byWho[e.to].heard+=e.followed; byWho[e.to].msgs+=e.msgs});
  const tops=Object.values(byWho).sort((a,b)=>b.heard-a.heard||b.msgs-a.msgs).slice(0,8);
  $('heard').innerHTML=tops.length?tops.map(x=>{const pct=Math.round(100*x.heard/Math.max(1,x.msgs));
    return `<div class=row><b>${esc(x.id)}</b>
      <div class=m>acted on ${N(x.heard)} of ${N(x.msgs)} received &middot; ${pct}% heard</div>
      <div class=bar><i style="width:${pct}%"></i></div></div>`}).join('')
    : '<div class=empty>No addressed messages yet — peers coordinate once two agents are alive.</div>';

  $('edges').innerHTML=eds.length?eds.slice(0,10).map(e=>{const pct=Math.round(100*e.followed/Math.max(1,e.msgs));
    return `<div class=row><b>${esc(e.from)} &rarr; ${esc(e.to)}</b>
      <div class=m>${N(e.msgs)} sent &middot; ${N(e.followed)} acted on &middot; ${pct}% heard</div>
      <div class=bar><i style="width:${pct}%"></i></div></div>`}).join('')
    : '<div class=empty>No edges yet.</div>';

  const rc=d.recent||[];
  $('recent').innerHTML=rc.length?rc.slice(0,20).map(m=>`<div class=row>
      <b>${esc(m.from)} &rarr; ${esc(m.to)}</b> ${m.followed?'<span style="color:var(--green)">&#10003; acted on</span>':'<span style="color:var(--dim)">&middot; no change followed</span>'}
      <div>${esc(m.body)}</div><div class=m>${when(m.ts)}</div></div>`).join('')
    : '<div class=empty>Nothing addressed yet.</div>';
}
tick(); setInterval(tick,4000);
</script>
</html>""")


MAP_PAGE = _page("""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<title>World Map — the settlement</title>
<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 var(--sans)}
header{padding:12px 20px;border-bottom:2px solid var(--line);display:flex;gap:16px;align-items:center;flex-wrap:wrap;background:linear-gradient(180deg,#f0f0ef,#f3f2f1)}
h1{font-size:15px;margin:0;}
a{color:var(--gold);text-decoration:none}
.age{font-size:12px;color:var(--dim);white-space:nowrap}
.meta{color:var(--dim);font-size:12px;margin-left:auto;display:flex;gap:16px;flex-wrap:wrap}
.meta b.f{color:var(--food)}.meta b.w{color:var(--wood)}.meta b.g{color:var(--gold)}
main{max-width:1150px;margin:0 auto;padding:16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow:hidden}
canvas{display:block;width:100%;height:auto}
.legend{display:flex;gap:16px;flex-wrap:wrap;padding:12px 16px;border-top:1px solid var(--line);color:var(--dim);font-size:12px}
.legend span{display:inline-flex;gap:8px;align-items:center}
.sw{width:10px;height:10px;border-radius:3px;display:inline-block}
.foot{color:var(--dim);font-size:11px;text-align:center;padding:12px}
</style>
<header><h1>World map</h1>
  <span class=age id=age>&mdash;</span>
  
  <span class=meta id=meta></span></header>
<main>
  <div class=card>
    <canvas id=cv></canvas>
    <div class=legend>
      <span><i class=sw style="background:#8d5a29"></i>house</span>
      <span><i class=sw style="background:#5a564c"></i>mill</span>
      <span><i class=sw style="background:#5a8c38"></i>lumber camp</span>
      <span><i class=sw style="background:#a27b16"></i>mining camp</span>
      <span><i class=sw style="background:#0f4ebd"></i>adopted development</span>
      <span><i class=sw style="background:#9e1a1a;border-radius:50%"></i>villager (colour = resource)</span>
      <span><i class=sw style="background:#a27b16;border-radius:50%"></i>herald</span>
      <span><i class=sw style="border:1.5px dashed #5a8c38;background:none;border-radius:50%"></i>proximity ring — camps inside earn +yield</span>
      <span id=mapcount style="margin-left:auto"></span>
    </div>
  </div>
  <div class=foot>Placements are assigned at build time and live in the same database as the economy.
  <b>Place matters</b>: a camp inside the dashed ring around its resource ground works it directly
  and adds to that yield — the ring is finite, so late camps land outside it and earn nothing extra.
  <b>The land wears out</b>: forest, berries and the gold seam are stock the camps work down —
  worked-out tiles fade and pay nothing. A full map never blocks a build.</div>
</main>
<script>
const cv=document.getElementById('cv'),g=cv.getContext('2d');
let D=null,mouse=null;                        // latest snapshot, hover position
cv.addEventListener('mousemove',ev=>{const r=cv.getBoundingClientRect();
  mouse={x:ev.clientX-r.left,y:ev.clientY-r.top}});
cv.addEventListener('mouseleave',()=>{mouse=null});
const hash=(x,y)=>{let h=(x*374761393+y*668265263)^(x*y*2246822519);h=(h^(h>>13))*1274126177;return ((h^(h>>16))>>>0)/4294967296};
const uhash=s=>{let h=2166136261;for(const ch of String(s)){h^=ch.charCodeAt(0);h=Math.imul(h,16777619)}return (h>>>0)/4294967296};
// resource grounds come from world state (sim.GROUNDS); fallback for old snapshots
let GROUNDS={food:{x:3.5,y:4.5},wood:{x:20.5,y:3.5},gold:{x:20.5,y:12.5}};
// entity-seeded PRNG: every placement draws with variety seeded by its DB id, so
// the same building renders identically on every run and every viewer's screen
const srand=seed=>{let a=(seed*2654435761)>>>0;return()=>{a|=0;a=(a+0x6D2B79F5)|0;
  let t=Math.imul(a^(a>>>15),1|a);t=(t+Math.imul(t^(t>>>7),61|t))^t;return((t^(t>>>14))>>>0)/4294967296}};
const shade=(hex,d)=>{const n=parseInt(hex.slice(1),16),r=Math.min(255,Math.max(0,(n>>16)+d)),
  gg=Math.min(255,Math.max(0,((n>>8)&255)+d)),b=Math.min(255,Math.max(0,(n&255)+d));
  return `rgb(${r},${gg},${b})`};
// registry-driven sprites: the server names shape/color/layer/rank per kind
// (m.registry). Grander works (higher rank) draw bigger; worn assets fade; every
// building sits on a ground shadow with a dark outline so it reads against terrain.
const OUTLINE='rgba(255,255,255,0.75)';
function outlineRect(x,y,w,h,col){g.fillStyle=col;g.fillRect(x,y,w,h);
  g.strokeStyle=OUTLINE;g.lineWidth=1;g.strokeRect(x+0.5,y+0.5,w-1,h-1);}
function outlinePath(col){g.fillStyle=col;g.fill();
  g.strokeStyle=OUTLINE;g.lineWidth=1;g.stroke();}
function drawBuilding(p,reg,T){
  const e=(reg&&reg[p.name])||{shape:'diamond',color:'#0f4ebd'};
  const R=srand((p.id||1)+7),v=R(),v2=R(),v3=R(),
    px=(p.x+0.5)*T,py=(p.y+0.5)*T,rk=Math.min(4,e.rank||2),
    s=T*(0.58+0.07*rk+v*0.08),x=px-s/2,y=py-s/2,
    col=shade(e.color,Math.round((v2-0.5)*36)),
    worn=Math.max(0.45,(p.condition==null?100:p.condition)/100);
  g.fillStyle='rgba(255,255,255,0.35)';g.beginPath();               // ground shadow
  g.ellipse(px,py+s*0.44,s*0.55,s*0.15,0,0,7);g.fill();
  g.globalAlpha=worn;
  if(e.shape==='house'){
    outlineRect(x,y+s*0.35,s,s*0.62,col);
    g.beginPath();                                            // two roof lines
    if(v2>0.5){g.moveTo(x-s*0.1,y+s*0.4);g.lineTo(px,y-s*0.12);g.lineTo(x+s*1.1,y+s*0.4);}
    else{g.moveTo(x-s*0.08,y+s*0.42);g.lineTo(x+s*0.35,y+s*0.04);g.lineTo(x+s*1.08,y+s*0.42);}
    g.closePath();outlinePath(shade('#e3e1df',Math.round((v-0.5)*28)));
    outlineRect(px-s*0.12+((v3-0.5)*s*0.3),y+s*0.62,s*0.24,s*0.35,'#f0efee'); // door
    g.fillStyle='#a27b16';g.fillRect(x+s*(v3>0.5?0.14:0.66),y+s*0.48,s*0.13,s*0.13);} // lit window
  else if(e.shape==='mill'){
    g.beginPath();g.moveTo(x+s*0.18,y+s*1.0);g.lineTo(x+s*0.3,y+s*0.22); // tapered tower
    g.lineTo(x+s*0.7,y+s*0.22);g.lineTo(x+s*0.82,y+s*1.0);g.closePath();outlinePath(col);
    g.beginPath();g.moveTo(x+s*0.24,y+s*0.24);g.lineTo(px,y-s*0.02);     // cap
    g.lineTo(x+s*0.76,y+s*0.24);g.closePath();outlinePath('#e3e1df');
    outlineRect(px-s*0.1,y+s*0.72,s*0.2,s*0.28,'#f0efee');               // door
    g.strokeStyle='#2e2b24';g.lineWidth=Math.max(1.5,T*0.045);
    const a=performance.now()/(800+v*400)+v2*6;                          // blades
    for(let i=0;i<4;i++){g.beginPath();g.moveTo(px,y+s*0.2);
      g.lineTo(px+Math.cos(a+i*Math.PI/2)*s*0.5,y+s*0.2+Math.sin(a+i*Math.PI/2)*s*0.5);g.stroke();}
    g.fillStyle='#2e2b24';g.beginPath();g.arc(px,y+s*0.2,s*0.06,0,7);g.fill();}
  else if(e.shape==='camp'){
    outlineRect(x,y+s*0.45,s,s*0.5,col);                                 // hut
    g.beginPath();g.moveTo(x-s*0.06,y+s*0.5);g.lineTo(px,y+s*0.12);      // roof
    g.lineTo(x+s*1.06,y+s*0.5);g.closePath();outlinePath('#e6e5e3');
    g.fillStyle=e.accent||'#8d5d2a';const n=2+Math.floor(v*3);           // stock pile
    for(let i=0;i<n;i++){g.beginPath();
      g.arc(x+s*(0.2+(n>1?i*0.6/(n-1):0.3)),y+s*1.0,s*0.11,0,7);g.fill();
      g.strokeStyle=OUTLINE;g.lineWidth=1;g.stroke();}}
  else if(e.shape==='tech'){
    g.fillStyle='rgba(255,255,255,0.9)';g.beginPath();                        // badge chip
    g.arc(px,py,s*0.42,0,7);g.fill();
    g.strokeStyle='#a27b16';g.lineWidth=1;g.stroke();
    g.strokeStyle=col;g.lineWidth=Math.max(1.5,T*0.04);
    g.beginPath();g.arc(px-s*0.12,py+s*0.14,s*0.15,0,7);g.stroke();      // wheel
    g.beginPath();g.moveTo(px-s*0.12,py-s*0.02);g.lineTo(px+s*0.3,py-s*0.2);g.stroke();}
  else{const d=s*(0.4+v*0.14);                                           // gem
    g.beginPath();g.moveTo(px,py-d);g.lineTo(px+d,py);g.lineTo(px,py+d);
    g.lineTo(px-d,py);g.closePath();outlinePath(e.color);
    g.beginPath();g.moveTo(px,py-d);g.lineTo(px+d*0.5,py-d*0.35);        // top facet
    g.lineTo(px-d*0.5,py-d*0.35);g.closePath();g.fillStyle='rgba(0,0,0,0.24)';g.fill();}
  g.globalAlpha=1;
  g.fillStyle='rgba(176,154,114,.8)';g.textAlign='center';               // name label
  g.font=`${Math.max(7,T*0.19)}px ui-monospace,Menlo,monospace`;
  g.fillText(p.name.replace(/_/g,' '),px,py+s*0.78);
}
function draw(){
  requestAnimationFrame(draw);
  if(!D||!D.map)return;
  const m=D.map,W=m.w,H=m.h;
  const cssW=cv.parentElement.clientWidth,T=cssW/W,cssH=T*H,dpr=window.devicePixelRatio||1;
  if(cv.width!==Math.round(cssW*dpr)){cv.width=Math.round(cssW*dpr);cv.height=Math.round(cssH*dpr);}
  cv.style.height=cssH+'px';
  g.setTransform(dpr,0,0,dpr,0,0);g.clearRect(0,0,cssW,cssH);
  const t=performance.now()/1000;
  for(let x=0;x<W;x++)for(let y=0;y<H;y++){          // terrain
    const h=hash(x,y);
    g.fillStyle=h<0.5?'#f5f5f4':'#f4f3f2';
    g.fillRect(x*T,y*T,T,T);
    if(h>0.87){g.fillStyle='#f2f1f1';g.fillRect(x*T+T*0.3,y*T+T*0.55,T*0.12,T*0.12);} // tufts
  }
  g.strokeStyle='rgba(255,255,255,0.45)';g.lineWidth=1;   // grid
  for(let x=0;x<=W;x++){g.beginPath();g.moveTo(x*T,0);g.lineTo(x*T,cssH);g.stroke();}
  for(let y=0;y<=H;y++){g.beginPath();g.moveTo(0,y*T);g.lineTo(cssW,y*T);g.stroke();}
  if(m.grounds)GROUNDS=Object.fromEntries(Object.entries(m.grounds).map(([r,[gx,gy]])=>[r,{x:gx+0.5,y:gy+0.5}]));
  // proximity rings: camps inside a ground's ring work it directly (+yield)
  if(m.proximity){const R=(m.proximity.radius+0.5)*T;
    for(const [r,a] of Object.entries(GROUNDS)){
      g.strokeStyle=r==='food'?'rgba(224,90,90,.25)':r==='wood'?'rgba(90,138,58,.3)':'rgba(224,178,58,.25)';
      g.setLineDash([4,5]);g.lineWidth=1.5;
      g.beginPath();g.arc(a.x*T,a.y*T,R,0,7);g.stroke();g.setLineDash([]);}}
  // the land itself, from world state: forest, berries, gold seam, water — each
  // tile fades as its stock is worked down (worked-out land is nearly gone)
  const maxStock=(m.terrain_bonus&&m.terrain_bonus.stock)||100;
  for(const tl of (m.terrain||[])){
    const cx=(tl.x+0.5)*T,cy=(tl.y+0.5)*T,hh=hash(tl.x,tl.y),
      life=tl.cls==='water'?1:Math.max(0.15,tl.stock/maxStock);
    if(tl.cls==='water'){g.fillStyle='#dfeef3';g.fillRect(tl.x*T+1,tl.y*T+1,T-2,T-2);
      g.strokeStyle='rgba(138,180,255,.3)';g.lineWidth=1;
      g.beginPath();g.moveTo(cx-T*0.25,cy+Math.sin(t*1.5+tl.x*2)*2);
      g.lineTo(cx+T*0.25,cy+Math.sin(t*1.5+tl.x*2)*2);g.stroke();continue;}
    g.globalAlpha=life;
    if(tl.cls==='forest'){const n=1+Math.floor(hh*3);
      for(let i=0;i<n;i++){const tx2=cx+(hash(tl.x+i+1,tl.y)-0.5)*T*0.6,
        ty2=cy+(hash(tl.x,tl.y+i+1)-0.5)*T*0.5;
        g.fillStyle='#e1f0d8';g.beginPath();g.moveTo(tx2,ty2-T*0.26);
        g.lineTo(tx2+T*0.16,ty2+T*0.12);g.lineTo(tx2-T*0.16,ty2+T*0.12);g.fill();
        g.fillStyle='#e6e5e3';g.fillRect(tx2-T*0.03,ty2+T*0.12,T*0.06,T*0.1);}}
    else if(tl.cls==='berries'){g.fillStyle='#983434';
      for(let i=0;i<2+Math.floor(hh*2);i++){g.beginPath();
        g.arc(cx+(hash(tl.x+9+i,tl.y)-0.5)*T*0.5,cy+(hash(tl.x,tl.y+9+i)-0.5)*T*0.5,T*0.1,0,7);g.fill();}}
    else if(tl.cls==='gold_seam'){g.fillStyle='#a27b16';
      const gx2=cx+(hh-0.5)*T*0.4;
      g.beginPath();g.moveTo(gx2,cy-T*0.12);g.lineTo(gx2+T*0.12,cy);
      g.lineTo(gx2,cy+T*0.12);g.lineTo(gx2-T*0.12,cy);g.fill();}
    g.globalAlpha=1;
  }
  // town centre
  const tc=m.town,tx=(tc[0]+0.5)*T,ty=(tc[1]+0.5)*T;
  g.fillStyle='#f3f2f1';g.fillRect(tx-T*0.7,ty-T*0.7,T*1.4,T*1.4);
  g.strokeStyle='#a27b16';g.lineWidth=2;g.strokeRect(tx-T*0.7,ty-T*0.7,T*1.4,T*1.4);
  g.fillStyle='#a27b16';g.font=`${Math.max(9,T*0.32)}px ui-monospace,Menlo,monospace`;
  g.textAlign='center';g.fillText('Town',tx,ty+T*0.1);
  // placements — one tile per built development, condition shown when worn
  const reg=m.registry||{},
    byLayer=[...m.placements].sort((a,b)=>((reg[a.name]||{}).layer||2)-((reg[b.name]||{}).layer||2)||a.y-b.y);
  for(const p of byLayer){
    const px=(p.x+0.5)*T,py=(p.y+0.5)*T;
    drawBuilding(p,reg,T);
    if(p.near&&m.proximity){g.fillStyle='#599933';g.textAlign='center';
      g.font=`${Math.max(8,T*0.22)}px ui-monospace,Menlo,monospace`;
      g.fillText('+'+m.proximity.pct+'%',px,py-T*0.42);}
    if(p.condition<100){
      g.fillStyle='#f7f7f6';g.fillRect(px-T*0.35,py+T*0.36,T*0.7,T*0.1);
      g.fillStyle=p.condition>50?'#18a04a':'#ad0b0b';
      g.fillRect(px-T*0.35,py+T*0.36,T*0.7*p.condition/100,T*0.1);}
  }
  // agents: villagers drift around the ground they work; the herald holds the town
  const afield={};
  for(const a of (D.agents||[])){
    const res=(a.task||'').split(' ')[1]||'food';
    if(a.role==='herald'){
      const hx=tx+T*1.1,hy=ty;
      g.fillStyle='#a27b16';g.beginPath();g.arc(hx,hy,T*0.16,0,7);g.fill();
      if(a.pending){g.strokeStyle='#b57303';g.lineWidth=2;
        g.beginPath();g.arc(hx,hy,T*(0.26+0.08*Math.sin(t*4)),0,7);g.stroke();}
      g.fillStyle='#846f48';g.font=`${Math.max(8,T*0.24)}px ui-monospace,Menlo,monospace`;
      g.fillText(a.uid,hx,hy+T*0.55);continue;}
    const gr=GROUNDS[res]||GROUNDS.food,r=uhash(a.uid),
      k=(afield[res]=(afield[res]||0)+1),
      wob=a.status==='running'?0.35:0.05,ang=k*2.39996+r*0.9,rad=0.9+((k*0.37+r)%1)*1.3,
      vx=(gr.x+Math.cos(ang+t*wob)*rad)*T,vy=(gr.y+Math.sin(ang+t*wob)*rad*0.8)*T,
      col=res==='food'?'#9e1a1a':res==='wood'?'#8d5d2a':'#a27b16';
    if(a.status==='running'){g.fillStyle=col;g.beginPath();g.arc(vx,vy,T*0.14,0,7);g.fill();}
    else{g.strokeStyle=col;g.lineWidth=2;g.beginPath();g.arc(vx,vy,T*0.13,0,7);g.stroke();}
    g.fillStyle='#846f48';g.textAlign='center';
    g.font=`${Math.max(8,T*0.24)}px ui-monospace,Menlo,monospace`;
    g.fillText(a.uid,vx,vy+T*0.5);
  }
  // hover: name the tile under the cursor — building (effect, condition, bonus)
  // or land (class, remaining stock). All data comes from the served snapshot.
  if(mouse){
    const mx=Math.floor(mouse.x/T),my=Math.floor(mouse.y/T);
    let lines=null;
    const p=m.placements.find(q=>q.x===mx&&q.y===my);
    if(p){const e=reg[p.name]||{};
      lines=[p.name.replace(/_/g,' '),e.effect||''];
      lines.push('condition '+(p.condition==null?100:p.condition)+'%');
      if(p.near&&m.proximity)lines.push('on its ground\\u2019s ring \\u2014 +'+m.proximity.pct+'% yield');
    }else if(mx===tc[0]&&my===tc[1]){lines=['Town centre','where the settlement grows from'];}
    else{const tl2=(m.terrain||[]).find(q=>q.x===mx&&q.y===my);
      if(tl2)lines=tl2.cls==='water'?['Water','never built on']:
        [tl2.cls.replace(/_/g,' '),
         tl2.stock>0?('stock '+tl2.stock+'/'+maxStock):'worked out \\u2014 pays nothing'];}
    if(lines){lines=lines.filter(Boolean);
      g.font=`${Math.max(9,T*0.24)}px ui-monospace,Menlo,monospace`;g.textAlign='left';
      const pad=8,lh=Math.max(12,T*0.32),
        w2=Math.max(...lines.map(l=>g.measureText(l).width))+pad*2,h2=lines.length*lh+pad*1.5,
        bx=Math.min(cssW-w2-4,mouse.x+14),by=Math.max(4,mouse.y-h2-10);
      g.fillStyle='rgba(255,255,255,0.94)';g.beginPath();g.roundRect(bx,by,w2,h2,6);g.fill();
      g.strokeStyle='#a27b16';g.lineWidth=1;g.stroke();
      lines.forEach((l,i)=>{g.fillStyle=i?'#846f48':'#a27b16';
        g.fillText(l,bx+pad,by+pad*0.75+lh*(i+0.72));});}
  }
}
async function load(){
  try{D=await (await fetch('/api/state')).json()}catch(e){return}
  document.getElementById('age').textContent=D.world.age+' · turn '+D.turn;
  document.getElementById('meta').innerHTML=
    `<span>food <b class=f>${D.world.food.toLocaleString()}</b></span>`+
    `<span>wood <b class=w>${D.world.wood.toLocaleString()}</b></span>`+
    `<span>gold <b class=g>${D.world.gold.toLocaleString()}</b></span>`+
    `<span>pop cap <b>${D.world.pop_cap}</b></span>`;
  document.getElementById('mapcount').textContent=
    `${D.map.placements.length} placed · ${(D.agents||[]).length} agents afield`;
}
load();setInterval(load,2000);requestAnimationFrame(draw);
</script>
</html>""")


_BOOT_TS = time.time()


def main(argv):
    # RECLAIM AT BOOT, before the driver starts. The nightly archive only runs while
    # the process is up and only after 02:00 UTC, and it needs headroom to compress
    # into — so neither helps a service that is already down on a full volume. Every
    # restart is therefore the one moment reclamation is both possible and useful.
    # anchor.reclaim() climbs a ladder because a WAL checkpoint is NOT free — it grows
    # the database file and fails outright at zero bytes, which I asserted here and
    # then measured to be false. Compacting the event log in place is the rung that
    # works at the floor: 0 bytes free -> 7.72 MB returned, on a full test volume.
    try:
        _reclaimed = anchor.reclaim(anchor.DB, sim.DB)
        for _step in _reclaimed["steps"]:
            print(f"[reclaim] boot — {_step}", file=sys.stderr, flush=True)
        _free_pct = 100 - _disk()["used_pct"]
        if _free_pct < 15:                        # still tight: fold history away now,
            _rep = anchor.archive_night()         # rather than waiting for 02:00
            print(f"[reclaim] boot archive: " + ("ran — "
                  f"{_rep['events_archived']:,} events, {_rep['freed_mb']}MB freed"
                  if _rep["ran"] else f"declined — {_rep['reason']}"),
                  file=sys.stderr, flush=True)
    except Exception as _e:                       # reclamation must never block boot
        print(f"[reclaim] skipped: {type(_e).__name__}: {str(_e)[:80]}",
              file=sys.stderr, flush=True)
    threading.Thread(target=_drive, daemon=True).start()
    threading.Thread(target=_health_sampler, daemon=True).start()
    try:
        import improve                            # Article XI: the world improves itself, gated
        print(f"[improve] scheduler {'started' if improve.start() else 'not started'} — "
              f"every {improve.INTERVAL_S // 3600}h, IMPROVE=0 disables", file=sys.stderr, flush=True)
    except Exception as _e:                       # noqa: BLE001 — the loop must never block boot
        print(f"[improve] skipped: {type(_e).__name__}: {str(_e)[:80]}", file=sys.stderr, flush=True)
    port = int(os.environ.get("PORT", "8788"))
    host = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    srv = QuietServer((host, port), Handler)
    print(f"AoE governor console -> http://{host}:{port}  (director auto-playing; Ctrl-C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main(sys.argv[1:])
