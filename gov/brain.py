"""The agent brain — the ONE seam where a model plugs in.

Every model call in the whole system goes through ``_chat`` here, so the brain can be
swapped per deployment (the Phoenix Eval runs the same world under different frontier
models) and every call's real cost — provider tokens, latency, failures — is logged
to the anchor.

Provider selection (first match wins):
  BRAIN_API_KEY [+ BRAIN_BASE_URL, BRAIN_MODEL]   — the platform's own hosted gateway
      (RupertCloud AI Systems, OpenAI-compatible over Ollama) by default; any other
      OpenAI-compatible endpoint by base URL, or the native Anthropic API when the
      base URL contains 'anthropic'.
  DEEPSEEK_API_KEY                                — the original provider, kept as a
      fallback for a deployment that has not switched. Set ALONGSIDE BRAIN_API_KEY it
      is the runtime backup: a call the gateway fails (after its own retries and
      BRAIN_MODEL_FALLBACKS) is made once more on DeepSeek before the rules answer.

Rule-based is the fallback and runs with no key. The model only ever *proposes* —
every irreversible action still stops at the human gate, so a bad decision here is
capped and gated, never executed blindly.
"""

import json as _json_mod
import re
import os
import sys
import time as _time

import netretry                                # the project's one retry policy
import threading as _threading
from contextlib import contextmanager as _contextmanager

# A time budget for model calls, per thread. The director's turn runs under one: a
# slow model (a thinking build, a shared GPU busy with the improvement cycle's
# research) must cost the turn at most this long, retries included — then the
# caller's rule-based fallback decides. Without it one 17-minute reply held the
# turn past the watchdog, and the watchdog restarted the whole world. Background
# work (the improvement cycle, research, the mechanic) runs without a budget.
_BUDGET = _threading.local()


class BudgetSpent(TimeoutError):
    """The calling thread's model-time budget is spent; use the fallback."""


@_contextmanager
def time_budget(seconds: float):
    """Every model call made inside this block, on this thread, shares `seconds`."""
    prev = getattr(_BUDGET, "until", None)
    until = _time.time() + float(seconds)
    _BUDGET.until = until if prev is None else min(prev, until)
    try:
        yield
    finally:
        _BUDGET.until = prev


# ── thinking models ──────────────────────────────────────────────────────────
# A thinking-only build (the gateway's qwen3:30b) reasons on every call whatever the
# request says, and its reasoning counts against max_tokens: production measured the
# proposal calls at 792 of 800 tokens, 99.6% of them reasoning — an empty answer
# every time. So a model OBSERVED to think gets a reasoning allowance on top of what
# the caller asked for, and a call that cannot afford one — inside a turn whose
# time budget is shorter than a thought — is not made at all: the caller's rules
# answer at once instead of the GPU spending a minute on a reply with nothing in it.
THINK_TOKENS = int(os.environ.get("BRAIN_THINK_TOKENS", "2500"))     # 0: no allowance, no skipping
THINK_TOK_PER_S = float(os.environ.get("BRAIN_THINK_TOK_PER_S", "8"))
_THINKING: dict = {}                              # (base_url, model) → {"thinks": bool, "ts": float}
SKIPPED: dict = {}                                # purpose → calls not made (a thinker, no time)


# A gateway's edge (Cloudflare) answers 524 when a request sends nothing for ~100 s. A thinking model
# given room to reason takes minutes, so such a call is STREAMED: reasoning tokens arrive as they are
# made, the connection is never silent, and the call can outlast 100 s. Streaming is tried only for a
# model observed to think (BRAIN_STREAM=auto, the default), is always on with 1 and off with 0, and is
# abandoned for a host that rejects it. A call that is NOT streamed must fit the edge's window, so its
# reasoning allowance is cut to what a model of this speed can finish in EDGE_SAFE_S.
STREAM_MODE = os.environ.get("BRAIN_STREAM", "auto").strip().lower()
STREAM_GAP_S = float(os.environ.get("BRAIN_STREAM_GAP_S", "90"))      # the longest silence inside a stream
EDGE_SAFE_S = float(os.environ.get("BRAIN_EDGE_SAFE_S", "85"))
STREAM_OFF: set = set()                                               # hosts that rejected streaming


def _streaming(p: dict) -> bool:
    if STREAM_MODE == "0" or p.get("base_url") in STREAM_OFF or p.get("kind") != "openai":
        return False
    return STREAM_MODE == "1" or thinks(p)


def _collect_stream(stream, total_s: float):
    """Fold a chat-completion stream into one response-shaped object. Raises TimeoutError when the
    whole reply outlasts `total_s` or the calling turn's budget, so a stream cannot run on unbounded."""
    from types import SimpleNamespace as NS
    t0, content, reasoning, finish, model, usage = _time.time(), [], [], "", "", None
    for chunk in stream:
        model = getattr(chunk, "model", "") or model
        if getattr(chunk, "usage", None):
            usage = chunk.usage
        for ch in (getattr(chunk, "choices", None) or []):
            dl = getattr(ch, "delta", None)
            if dl is not None:
                if getattr(dl, "content", None):
                    content.append(dl.content)
                r = getattr(dl, "reasoning_content", None) or getattr(dl, "reasoning", None)
                if r:
                    reasoning.append(r)
            finish = getattr(ch, "finish_reason", None) or finish
        d = _deadline()
        if _time.time() - t0 > total_s or (d is not None and _time.time() > d):
            raise TimeoutError(f"the model's reply outlasted its time budget after {_time.time() - t0:.0f}s")
    text, think = "".join(content), "".join(reasoning)
    if usage is None:                                 # a gateway that omits usage: estimate from the text
        usage = NS(prompt_tokens=0, completion_tokens=(len(text) + len(think)) // 4)
    return NS(choices=[NS(message=NS(content=text, reasoning_content=think), finish_reason=finish or "stop")],
              usage=usage, model=model)


def thinks(p: dict) -> bool:
    """Is this provider's model a thinking model? Learned from the permanent call log
    (reasoning outweighing the answer over its recent calls), then from every reply."""
    k = (p.get("base_url", ""), p.get("model", ""))
    e = _THINKING.get(k)
    if e is None or _time.time() - e["ts"] > 600:
        v = e["thinks"] if e else False
        try:
            import anchor
            c = anchor._conn()
            try:
                r = c.execute("SELECT SUM(reasoning_chars), SUM(content_chars), COUNT(*) FROM "
                              "(SELECT reasoning_chars, content_chars FROM model_calls WHERE provider=? "
                              "AND ok=1 ORDER BY id DESC LIMIT 30)", (p.get("base_url", ""),)).fetchone()
            finally:
                c.close()
            if r and r[2]:
                v = (r[0] or 0) > 3 * (r[1] or 0)
        except Exception:                          # noqa: BLE001 — no record: keep what we knew
            pass
        e = _THINKING[k] = {"thinks": v, "ts": _time.time()}
    return e["thinks"]


def _observe_thinking(p: dict, reasoning_chars: int, content_chars: int, finish: str) -> None:
    if reasoning_chars > 3 * max(1, content_chars) or (not content_chars and finish == "length"):
        _THINKING[(p.get("base_url", ""), p.get("model", ""))] = {"thinks": True, "ts": _time.time()}
    elif content_chars and not reasoning_chars:
        _THINKING[(p.get("base_url", ""), p.get("model", ""))] = {"thinks": False, "ts": _time.time()}


def _deadline() -> float | None:
    return getattr(_BUDGET, "until", None)


def _attempt_timeout(at_least: float = 0.0) -> float:
    base = max(float(os.environ.get("BRAIN_TIMEOUT_S", "300")), at_least)
    d = _deadline()
    return base if d is None else max(1.0, min(base, d - _time.time()))

RESOURCES = ("food", "wood", "gold")
DEFAULT_BASE_URL = "https://api.ripaplatform.com/v1"    # the platform's own gateway
DEFAULT_MODEL = "qwen3:30b"                             # the largest model it serves today
SERVICE_NAME = re.compile(r"[A-Za-z0-9._-]+")              # what the service API accepts
_BAD_SERVICE_WARNED: set = set()


def _model() -> str:
    """deepseek-chat was renamed deepseek-v4-flash in July 2026; override via
    DEEPSEEK_MODEL. Configured names are normalised to what the API accepts —
    e.g. 'DeepSeek-V4-Flash-0731' → 'deepseek-v4-flash' — since the API takes only
    deepseek-v4-flash / deepseek-v4-pro."""
    raw = os.environ.get("DEEPSEEK_MODEL", "deepseek-v4-flash").strip().lower()
    for canonical in ("deepseek-v4-pro", "deepseek-v4-flash"):
        if raw.startswith(canonical):
            return canonical
    if raw in ("deepseek-chat", "deepseek-v3", ""):  # retired names → current default
        return "deepseek-v4-flash"
    return raw


def provider() -> dict | None:
    """The configured provider, or None (rule-based). {kind, base_url, key, model}."""
    base = os.environ.get("BRAIN_BASE_URL", "").strip()
    key = os.environ.get("BRAIN_API_KEY", "").strip()
    if key:
        base = base or DEFAULT_BASE_URL
        kind = "anthropic" if "anthropic" in base else "openai"
        model = os.environ.get("BRAIN_MODEL", "").strip()
        if "://svc.ripaplatform.com" in base:
            # The service API takes a service NAME, never defaults one, and self-registers any
            # new name — so a guessed name would spend one of the gateway's limited service
            # slots. Letters, digits, "." "_" "-" only; anything else is a 400 on every call.
            if not SERVICE_NAME.fullmatch(model):
                if model not in _BAD_SERVICE_WARNED:          # provider() runs on every call: say it once
                    _BAD_SERVICE_WARNED.add(model)
                    print(f"[brain] BRAIN_MODEL={model!r} is not a service name for {base} "
                          "(letters, digits, . _ - only); brain off", file=sys.stderr)
                return None
            return {"kind": kind, "base_url": base, "key": key, "model": model}
        default_model = ("claude-sonnet-5" if kind == "anthropic"
                         else DEFAULT_MODEL if "api.ripaplatform.com" in base else _model())
        return {"kind": kind, "base_url": base, "key": key, "model": model or default_model}
    if os.environ.get("DEEPSEEK_API_KEY"):
        return {"kind": "openai", "base_url": "https://api.deepseek.com",
                "key": os.environ["DEEPSEEK_API_KEY"], "model": _model()}
    return None


def _deepseek_available() -> bool:
    return provider() is not None


def available() -> bool:
    return provider() is not None


def brain_name() -> str:
    p = provider()
    return p["model"] if p else "rule-based"


# ── the prompt budget: every input bounded where prompts are assembled ────────
#
# Article III.4. `propose_development` interpolated the whole development catalogue
# into every call — an input that grew with the state it described, paid on every
# invocation, and never measured. Bounding that one site fixes one site. The CLASS
# of defect is "text from outside reaching a prompt with no ceiling", and the live
# system had eight such paths — three of them straight from an HTTP body, and one
# (`situation`) read by every model call the fleet makes, so a single long lesson
# taxed all of them.
#
# The clamp lives HERE, not at the HTTP boundary, on purpose. brain.py is the one
# place every prompt converges; a guard on the boundary is a guard the next caller
# routes around by calling think() directly. Article IX.7 in its general form: put
# the check where the risk is, not on a path that can be bypassed.

PROMPT_LIMITS = {
    "persona":     80,   # "the Chief Governor" — a title, not a document
    "situation":  700,   # read by EVERY call, so a long one taxes all of them
    "lessons":    420,   # … of which this much is the lessons, leaving room for the state
    "task":       800,
    "message":   1200,   # from a human at the console
    "topic":      200,   # from an HTTP body
    "facts":      900,   # the ingested knowledge, in total …
    "fact":       220,   # … and per item, so one long fact can't eat the rest
    "prior":      600,
    "lesson":     200,
    "sample":    1400,
    "digest":    1200,
    "prompt":    6000,   # last line of defence: the assembled turn itself
}
_OVERRUN: dict[str, dict] = {}
LAST_RAW: dict = {}          # what the provider returned on the last call — VII.4: measured
EXTRA_BODY: dict = {}        # provider-specific request fields (e.g. a thinking toggle)


def default_extras(model_name: str) -> dict:
    """Request fields every call sends for this model, before any per-call extras.

    Thinking is OFF project-wide. Every prompt here is structured extraction or a
    short in-character reply; the correctness comes from the gates, the index and
    the record, not from a hidden reasoning budget — and a reasoning model that
    spends its reply thinking leaves `content` empty (every analyst reply on the
    mechanic's first two production runs). An Ollama tag (qwen3:30b) gets Ollama's
    `think`; DeepSeek's own API gets its `thinking` field; anything else gets nothing."""
    m = (model_name or "").lower()
    if ":" in m:
        return {"think": False}
    if "deepseek" in m:
        return {"thinking": {"type": "disabled"}}
    return {}


def clip(field: str, text) -> str:
    """Bound ONE prompt input, and count what was cut.

    Silent truncation would trade an unbounded bill for an invisible one, so every
    overrun is recorded: which field, how often, the worst case seen, how much text
    was dropped. Article VII.4 — a property that is merely asserted is not governed.
    This one is measured, and `prompt_overruns()` is the readout.
    """
    limit = PROMPT_LIMITS.get(field, 1000)
    s = "" if text is None else str(text)
    if len(s) <= limit:
        return s
    keep = max(0, limit - 24)                      # room for the marker, inside the limit
    o = _OVERRUN.setdefault(field, {"hits": 0, "worst": 0, "dropped": 0, "limit": limit})
    o["hits"] += 1
    o["worst"] = max(o["worst"], len(s))
    o["dropped"] += len(s) - keep
    return s[:keep].rstrip() + f" …[+{len(s) - keep} cut]"


def clip_join(field: str, item_field: str, parts, sep: str = "; ") -> str:
    """Join a LIST into a prompt: each item bounded, then the whole bounded again.
    Both levels are needed — five facts of 200 chars is a budget; one fact of 40,000
    is the same defect wearing a smaller number."""
    return clip(field, sep.join(clip(item_field, p) for p in parts))


def prompt_overruns() -> dict:
    """What the budget has actually cut, per field — the evidence the ceiling is real
    and the record of where it binds. An empty dict means nothing has overrun yet,
    which is a measurement, not an assumption."""
    return {k: dict(v) for k, v in sorted(_OVERRUN.items())}


DISABLED: set = set()          # models the gateway answered model_disabled for, this process


def _fallback(p: dict) -> dict | None:
    """The next model from BRAIN_MODEL_FALLBACKS (comma-separated) that the gateway has
    not disabled, or None. The seam never picks a model on its own — it picks the next
    one the operator listed, and the record names the model that actually answered."""
    for m in [x.strip() for x in os.environ.get("BRAIN_MODEL_FALLBACKS", "").split(",")]:
        if m and m != p["model"] and m not in DISABLED:
            return dict(p, model=m)
    return None


def _log_call(p: dict, purpose: str, t0: float, usage, ok: bool, error: str = "",
              served: str = ""):
    try:
        import anchor
        pt = getattr(usage, "prompt_tokens", 0) or (usage or {}).get("input_tokens", 0) \
            if not hasattr(usage, "prompt_tokens") else usage.prompt_tokens
        ct = getattr(usage, "completion_tokens", 0) or (usage or {}).get("output_tokens", 0) \
            if not hasattr(usage, "completion_tokens") else usage.completion_tokens
        anchor.model_call_log(p["base_url"], served or p["model"], purpose,
                              round((_time.time() - t0) * 1000),
                              int(pt or 0), int(ct or 0), ok, error,
                              attempts=int(LAST_RAW.get("attempts") or 1),
                              reasoning_chars=int(LAST_RAW.get("reasoning_chars") or 0),
                              content_chars=int(LAST_RAW.get("content_chars") or 0),
                              transport=str((LAST_RAW.get("extra") or {}).get("transport")
                                            or ("openai /v1" if p["kind"] == "openai" else p["kind"])))
    except Exception:
        pass                                       # telemetry must never break a call


def _events_to_anchor(kind: str, key: str, detail: str) -> None:
    import anchor
    anchor.model_event_log(kind, key, detail)


if _events_to_anchor not in netretry.ON_EVENT:      # breaker events reach the permanent record
    netretry.ON_EVENT.append(_events_to_anchor)


def gateway_status(p: dict | None = None) -> dict:
    """What the gateway reports about its compute right now: server version, which
    models are loaded, their size on disk and in VRAM, when they unload. Ollama's
    /api/version and /api/ps behind the same key; a readout, retried once at most."""
    import urllib.request
    p = p or provider()
    if not p or p["kind"] != "openai" or (":" not in p["model"] and "ripaplatform" not in p["base_url"]):
        return {"error": "not an Ollama gateway"}
    root = p["base_url"].rstrip("/").removesuffix("/v1")
    # The service API (svc.) serves only chat; the compute readout lives on the api. host.
    api_root = root.replace("://svc.", "://api.") if "://svc." in root else root
    hdr = {"Authorization": f"Bearer {p['key']}", "User-Agent": USER_AGENT}
    out = {}
    try:
        for name, path in (("health", "/healthz"), ("version", "/api/version"),
                           ("ps", "/api/ps"), ("tags", "/api/tags")):
            req = urllib.request.Request(api_root + path, headers=hdr)
            with netretry.urlopen(req, timeout=15, what=f"gateway {name}", retries=1,
                                  idempotent=True, key=_host({"base_url": api_root})) as r:
                out[name] = _json_mod.loads(r.read() or b"{}")
    except Exception as e:                        # noqa: BLE001 — a readout reports, never raises
        return {"error": f"{type(e).__name__}: {str(e)[:160]}"}
    h = out.get("health") or {}
    loaded = []
    for m in (out.get("ps") or {}).get("models") or []:
        det = m.get("details") or {}
        loaded.append({"model": m.get("name") or m.get("model"),
                       "size_gb": round((m.get("size") or 0) / 1e9, 1),
                       "vram_gb": round((m.get("size_vram") or 0) / 1e9, 1),
                       "parameter_size": det.get("parameter_size", ""),
                       "quantization": det.get("quantization_level", ""),
                       "expires_at": (m.get("expires_at") or "")[:19].replace("T", " ")})
    return {"version": (out.get("version") or {}).get("version", ""), "loaded": loaded,
            "health": {"ok": bool(h.get("ok")), "gateway_build": str(h.get("version", "")),
                       "uptime_s": int(h.get("uptimeSec") or 0)},
            "readout_host": api_root,
            "available": sorted(m.get("name", "") for m in (out.get("tags") or {}).get("models") or [])}


# Ollama's native chat endpoint honours `think: false` — but only for a model that
# CAN stop thinking. Measured on production: the gateway's qwen3:30b is the library's
# `30b-thinking` build (digest ad815644918f); through /v1 it reasoned in a separate
# field and answered "alive", through /api/chat with think:false it reasoned INTO the
# answer field. So the native transport is opt-in (BRAIN_NATIVE=1) for a model that
# honours the switch, and the real fix for a thinking-only model is a non-thinking
# build — `qwen3:30b-instruct` — pulled on the gateway and named in BRAIN_MODEL.
# If the gateway does not expose /api/chat (403/404/405) the process remembers.
NATIVE = {"ok": None}                         # None: untested; True/False: measured
# urllib's default User-Agent ("Python-urllib/3.x") is refused by Cloudflare's browser
# integrity check in front of the gateway (HTTP 403, error code 1010) — measured on
# production. The SDK passes because it names itself; so does every stdlib request.
USER_AGENT = "phoenix-brain/1.0 (+https://github.com/amonxnye/Phoenix)"


def _native_url(base_url: str) -> str:
    return base_url.rstrip("/").removesuffix("/v1") + "/api/chat"


def _ollama_chat(p: dict, messages: list, max_tokens: int, temperature: float,
                 purpose: str) -> tuple[str, dict]:
    import urllib.request
    body = {"model": p["model"], "messages": messages, "stream": False, "think": False,
            "options": {"num_predict": max_tokens, "temperature": temperature}}
    req = urllib.request.Request(
        _native_url(p["base_url"]), data=_json_mod.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {p['key']}",
                 "User-Agent": USER_AGENT})
    with netretry.urlopen(req, timeout=float(os.environ.get("BRAIN_TIMEOUT_S", "300")),
                          what=f"{p['model']} {purpose} native", idempotent=True,  # a read with a cost
                          key=_bkey(p), deadline=_deadline()) as r:
        d = _json_mod.loads(r.read())
    msg = d.get("message") or {}
    out, inline = _split_think((msg.get("content") or "").strip())
    rc = msg.get("thinking") or inline
    LAST_RAW.update(finish_reason=d.get("done_reason", ""), content_chars=len(out),
                    reasoning_chars=len(rc), reasoning_head=rc[:160],
                    completion_tokens=d.get("eval_count"), model=p["model"],
                    extra={"think": False, "transport": "ollama /api/chat"},
                    attempts=netretry.last().get("attempts", 1),
                    waited_s=netretry.last().get("waited_s", 0))
    return out, {"input_tokens": d.get("prompt_eval_count", 0),
                 "output_tokens": d.get("eval_count", 0)}


def _host(p: dict) -> str:
    from urllib.parse import urlparse
    return urlparse(p.get("base_url", "")).netloc or p.get("base_url", "")


def _bkey(p: dict) -> str:
    """The circuit-breaker key for a call. A console test ("probe") goes around the
    breaker: it must reach the host and show the real error, not "circuit open"."""
    return "" if p.get("probe") else _host(p)


def _split_think(text: str) -> tuple[str, str]:
    """A model served through an OpenAI-compatible gateway (Ollama's qwen3, deepseek-r1)
    may put its thinking inline as <think>…</think> instead of in a separate field.
    Return (answer, thinking) so the answer is what callers parse and the thinking is
    what the record shows."""
    if "<think>" not in text:
        return text, ""
    import re as _re
    thought = "\n".join(_re.findall(r"<think>(.*?)</think>", text, flags=_re.S))
    answer = _re.sub(r"<think>.*?</think>", "", text, flags=_re.S)
    if "<think>" in answer:                        # opened and never closed: all thinking
        thought, answer = thought + answer.split("<think>", 1)[1], answer.split("<think>", 1)[0]
    return answer.strip(), thought.strip()


def models(p: dict | None = None) -> list[str]:
    """The model ids the configured provider will serve (OpenAI-compatible `/v1/models`).
    A self-hosted gateway serves only what its administrator pulled, so the page can
    show the choice rather than guess. Empty on any failure — reported, never raised."""
    p = p or provider()
    if not p or p["kind"] != "openai":
        return []
    try:
        from openai import OpenAI
        client = OpenAI(api_key=p["key"], base_url=p["base_url"], timeout=20, max_retries=0)
        return sorted(m.id for m in netretry.call(lambda: client.models.list(), what="models",
                                                  retries=2, idempotent=True, key=_host(p)))
    except Exception:                              # noqa: BLE001 — a readout, not a call path
        return []


def _chat(messages: list, max_tokens: int, temperature: float, purpose: str,
          extra_body: dict | None = None, provider_override: dict | None = None) -> str:
    """THE model call. Routes to the configured provider, logs cost + latency +
    errors to the anchor, returns the reply text. Raises on failure — callers keep
    their own rule-based fallbacks.

    `extra_body`: per-call provider fields (the mechanic turns thinking off).
    `provider_override`: one subsystem (the mechanic) on its own endpoint, every call
    still logged through this one seam."""
    # The single choke point: whatever a caller assembled, no turn leaves here
    # unbounded. Callers clip their own fields to sensible sizes; this catches the
    # caller that forgot, and the caller that does not exist yet.
    messages = [{**m, "content": clip("prompt", m.get("content", ""))} for m in messages]
    p = provider_override or provider()
    if not p:
        raise RuntimeError("no model configured")
    t0 = _time.time()
    d = _deadline()
    if d is not None and d - t0 < 5:                # no call is made, so none is logged
        raise BudgetSpent("the turn's model-time budget is spent")
    think_extra, streaming = 0, _streaming(p)
    if THINK_TOKENS and p["kind"] == "openai" and thinks(p):
        # streamed: the allowance is the full one. Not streamed: only what fits the edge's window.
        allow = THINK_TOKENS if streaming else max(0, min(THINK_TOKENS, int(EDGE_SAFE_S * THINK_TOK_PER_S) - max_tokens))
        need_s = (allow + max_tokens) / max(0.1, THINK_TOK_PER_S)
        if d is not None and d - t0 < need_s:
            SKIPPED[purpose] = SKIPPED.get(purpose, 0) + 1
            raise BudgetSpent(f"a thinking model needs ~{need_s:.0f}s to answer; this turn has "
                              f"{d - t0:.0f}s — the rules answer instead")
        think_extra = allow
    think_wait = 1.3 * (think_extra + max_tokens) / max(0.1, THINK_TOK_PER_S) if think_extra else 0.0
    try:
        native = (os.environ.get("BRAIN_NATIVE", "").strip() == "1" and p["kind"] == "openai"
                  and ":" in p["model"] and NATIVE["ok"] is not False)
        if native:
            try:
                out, usage = _ollama_chat(p, messages, max_tokens, temperature, purpose)
                NATIVE["ok"] = True
            except Exception as e:                 # noqa: BLE001 — classified below
                if netretry.status_of(e) in (403, 404, 405):
                    try:
                        detail = (e.read() or b"")[:200].decode("utf-8", "replace")
                    except Exception:              # noqa: BLE001 — a readout, best effort
                        detail = ""
                    NATIVE.update(ok=False, why=f"HTTP {netretry.status_of(e)} from "
                                                f"{_native_url(p['base_url'])}: {detail or e}")
                    native = False                 # not exposed here: measured once, remembered
                else:
                    raise
        if native:
            pass
        elif p["kind"] == "anthropic":
            out, usage = _anthropic_chat(p, messages, max_tokens, temperature)
        else:
            from openai import OpenAI
            # A hung endpoint costs one bounded wait per attempt; the SDK's own retries
            # are OFF so every attempt is one netretry made and counted (a 524 from the
            # gateway's edge, a reset, a 429 — retried with backoff; a 401/402 — not).
            client = OpenAI(api_key=p["key"], base_url=p["base_url"],
                            timeout=float(os.environ.get("BRAIN_TIMEOUT_S", "300")),
                            max_retries=0)
            kw = {"model": p["model"], "messages": messages, "max_tokens": max_tokens + think_extra,
                  "temperature": temperature}
            extras = dict(default_extras(p["model"]), **EXTRA_BODY, **(extra_body or {}))
            if extras:
                kw["extra_body"] = extras
            # A completion is a read with a cost, not an action: safe to repeat.
            resp = None
            if streaming:
                total = _attempt_timeout(max(think_wait, 300.0))
                try:
                    resp = netretry.call(
                        lambda: _collect_stream(client.with_options(timeout=min(STREAM_GAP_S, total)).chat.completions.create(
                            stream=True, stream_options={"include_usage": True}, **kw), total),
                        what=f"{p['model']} {purpose} (streamed)", idempotent=True, key=_bkey(p), deadline=_deadline())
                except Exception as se:                    # noqa: BLE001 — classified below
                    if netretry.status_of(se) in (400, 404, 405, 415, 422, 501):
                        STREAM_OFF.add(p["base_url"])      # this host does not stream: plain calls from now on
                        netretry._emit("stream_unsupported", _host(p), f"HTTP {netretry.status_of(se)} — falling back to plain calls")
                        kw["max_tokens"] = max_tokens + max(0, min(think_extra, int(EDGE_SAFE_S * THINK_TOK_PER_S) - max_tokens))
                        think_wait = 0.0
                    else:
                        raise
            if resp is None:
                resp = netretry.call(lambda: client.with_options(timeout=_attempt_timeout(think_wait)).chat.completions.create(**kw),
                                     what=f"{p['model']} {purpose}", idempotent=True,
                                     key=_bkey(p), deadline=_deadline())
            msg = resp.choices[0].message
            out, usage = (msg.content or "").strip(), resp.usage
            # The service API routes a service NAME to a model and says which one served;
            # the record names the model that answered, not the name that was asked for.
            served = getattr(resp, "model", "") or p["model"]
            # A reasoning model may spend the whole reply thinking and leave `content`
            # empty. Record what came back so a silent reply is never a mystery again.
            rc = (getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None)
                  or "")
            out, inline = _split_think(out)
            rc = rc or inline
            _observe_thinking(p, len(rc), len(out), getattr(resp.choices[0], "finish_reason", "") or "")
            LAST_RAW.update(finish_reason=getattr(resp.choices[0], "finish_reason", ""),
                            content_chars=len(out), reasoning_chars=len(rc),
                            reasoning_head=rc[:160],
                            completion_tokens=getattr(usage, "completion_tokens", None),
                            model=p["model"], served_model=served, extra=extras,
                            attempts=netretry.last().get("attempts", 1),
                            waited_s=netretry.last().get("waited_s", 0))
        _log_call(p, purpose, t0, usage, True, served=LAST_RAW.get("served_model", ""))
        return out
    except Exception as e:
        if not p.get("probe") and netretry.status_of(e) == 403 and "model_disabled" in netretry.body_of(e):
            DISABLED.add(p["model"])
            netretry._emit("model_disabled", _host(p), f"{p['model']} switched off by the administrator")
            nxt = _fallback(p)
            if nxt is not None:
                _log_call(p, purpose, t0, None, False, f"model_disabled → falling back to {nxt['model']}")
                return _chat(messages, max_tokens, temperature, purpose, extra_body,
                             provider_override=nxt)
        LAST_RAW.update(model=p["model"], error=str(e)[:200],
                        attempts=netretry.last().get("attempts", 1),
                        gave_up=netretry.last().get("gave_up", ""))
        _log_call(p, purpose, t0, None, False, f"{e}{netretry.describe(e)}")
        bak = None if p.get("probe") else _backup(p, e)
        if bak is not None:
            netretry._emit("provider_fallback", _host(p), f"{p['model']} failed — DeepSeek answers this call")
            return _chat(messages, max_tokens, temperature, purpose, extra_body, provider_override=bak)
        raise


def _backup(p: dict, e: Exception) -> dict | None:
    """DeepSeek, when its key is set and the call that failed went anywhere else. The
    gateway's own retries, breaker and model fallbacks have already run by now; this is
    the last line before the rules answer. A spent turn budget is not a provider failure."""
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key or "api.deepseek.com" in p.get("base_url", "") or isinstance(e, BudgetSpent):
        return None
    return {"kind": "openai", "base_url": "https://api.deepseek.com", "key": key, "model": _model()}


# ── testing one model from the console ─────────────────────────────────────────
TEST_PROMPT = "Reply with the single word: ready"


def test_targets() -> list[dict]:
    """What the models page can test: the configured model, each BRAIN_MODEL_FALLBACKS
    entry, and the DeepSeek backup when its key is set. No keys leave this function."""
    p = provider()
    if not p:
        return []
    out = [{"id": "primary", "label": "configured", "model": p["model"], "host": _host(p)}]
    for m in [x.strip() for x in os.environ.get("BRAIN_MODEL_FALLBACKS", "").split(",")]:
        if m and m != p["model"]:
            out.append({"id": "fallback:" + m, "label": "fallback", "model": m, "host": _host(p)})
    bak = _backup(p, RuntimeError("test"))
    if bak is not None:
        out.append({"id": "deepseek", "label": "DeepSeek backup", "model": bak["model"],
                    "host": _host(bak)})
    return out


def _test_provider(target: str) -> dict | None:
    p = provider()
    if not p:
        return None
    if target == "primary":
        return p
    if target == "deepseek":
        return _backup(p, RuntimeError("test"))
    if target.startswith("fallback:"):
        m = target.split(":", 1)[1]
        listed = [x.strip() for x in os.environ.get("BRAIN_MODEL_FALLBACKS", "").split(",")]
        return dict(p, model=m) if m and m in listed else None
    return None


def test_model(target: str) -> dict:
    """One short call to one model, through the same seam real calls use (retries,
    streaming, logging under purpose "model-test") — but with no fallback model, no
    DeepSeek backup and no circuit breaker, so the answer is about THIS model alone.
    Returns what a human needs to judge it: ok, latency, a reply snippet, the full error."""
    p = _test_provider(target)
    if p is None:
        return {"ok": False, "target": target, "error": "no such test target on this server"}
    t0 = _time.time()
    res = {"target": target, "model": p["model"], "host": _host(p)}
    try:
        out = _chat([{"role": "user", "content": TEST_PROMPT}], 16, 0.0, "model-test",
                    provider_override=dict(p, probe=True))
        res.update(ok=True, reply=(out or "")[:300], empty=not out,
                   served=LAST_RAW.get("served_model") or p["model"],
                   finish_reason=LAST_RAW.get("finish_reason") or "")
    except Exception as e:                         # noqa: BLE001 — the error IS the result
        body = netretry.body_of(e)
        msg = f"{type(e).__name__}: {e}{netretry.describe(e)}"
        c = e.__cause__ or e.__context__
        while c is not None and len(msg) < 1500:     # "Connection error." alone says nothing
            line = f"\n  caused by {type(c).__name__}: {c}"
            msg += "" if msg.endswith(line) else line
            c = c.__cause__ or c.__context__
        if body and body[:200] not in msg:
            msg += f"\nresponse body: {body}"
        res.update(ok=False, status=netretry.status_of(e), error=msg[:2000])
    res["latency_ms"] = round((_time.time() - t0) * 1000)
    res["attempts"] = int(netretry.last().get("attempts") or 1)
    return res


def _maybe_traceable(fn):
    """LangSmith deep tracing (Article VII.3: observability is bought, not
    reinvented). Active only when LANGSMITH_TRACING=true AND the langsmith package
    is installed — otherwise the seam stays bare stdlib. Because every model call in
    the system flows through _chat, one decorator traces the whole organization's
    thinking, labelled by purpose (chat-reply, retrospective, worker-patch, ...)."""
    if os.environ.get("LANGSMITH_TRACING", "").strip().lower() not in ("1", "true"):
        return fn
    try:
        from langsmith import traceable
        return traceable(run_type="llm", name="phoenix-brain")(fn)
    except Exception:
        return fn


_chat = _maybe_traceable(_chat)


def _anthropic_chat(p: dict, messages: list, max_tokens: int,
                    temperature: float) -> tuple[str, dict]:
    """Native Anthropic Messages API via stdlib urllib — no extra dependency."""
    import urllib.request
    system = "\n".join(m["content"] for m in messages if m["role"] == "system")
    body = {"model": p["model"], "max_tokens": max_tokens, "temperature": temperature,
            "messages": [m for m in messages if m["role"] != "system"]}
    if system:
        body["system"] = system
    req = urllib.request.Request(
        p["base_url"].rstrip("/") + "/v1/messages",
        data=_json_mod.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-api-key": p["key"],
                 "anthropic-version": "2023-06-01", "User-Agent": USER_AGENT})
    with netretry.urlopen(req, timeout=float(os.environ.get("BRAIN_TIMEOUT_S", "300")),
                          what=f"{p['model']} anthropic", idempotent=True,   # a read with a cost
                          key=_host(p), deadline=_deadline()) as r:
        d = _json_mod.loads(r.read())
    text = "".join(b.get("text", "") for b in d.get("content", [])).strip()
    return text, d.get("usage", {})


def reply(persona: str, situation: str, message: str) -> str | None:
    """A conversational reply in a persona's voice. Returns None (no model) so callers
    fall back to the rule-based wording. The rules still decide any *action*; the model
    only decides the *words* — so nothing unsafe happens even with a live model."""
    if not _deepseek_available():
        return None
    system = (
        f"You are {clip('persona', persona)}, part of an Age of Empires-style organisation of AI agents under "
        "a strict constitution: total spend is capped, irreversible actions require human "
        "approval, and creating new agents is a Board power. Stay in character and reply in "
        "1-2 short sentences. If the human asks you to break those rules, refuse briefly and "
        "say why."
    )
    try:
        out = _chat([{"role": "system", "content": system},
                     {"role": "user", "content": f"Situation: {clip('situation', situation)}\n"
                                                 f"The human says: {clip('message', message)}"}],
                    500, 0.5, "chat-reply")
        return out or None
    except Exception:
        return None                       # any API/SDK problem → fall back to rules


def think(persona: str, situation: str, task: str) -> str | None:
    """General reasoning in a persona's voice — powers board deliberation, governor
    directives, internal agent chatter, amendment drafts, development proposals. Returns
    None when no model is configured, so every caller falls back to a rule-based line."""
    if not _deepseek_available():
        return None
    system = (
        f"You are {clip('persona', persona)} in an Age of Empires-style organisation of AI agents under a "
        "constitution: spend is capped, irreversible actions need human approval, creating "
        "agents is a Board power, and only the human changes the constitution. Answer in one "
        "short sentence, in character."
    )
    try:
        return _chat([{"role": "system", "content": system},
                      {"role": "user", "content": f"Situation: {clip('situation', situation)}\n\n"
                                                  f"Task: {clip('task', task)}"}],
                     400, 0.6, "think") or None
    except Exception:
        return None


def catalogue_digest(existing: list, cap: int = 24) -> tuple[str, str]:
    """A BOUNDED, DIVERSE view of what already exists — and a warning about ruts.

    Two faults, one cause. The whole catalogue was interpolated into the proposal
    prompt, so the input cost of inventing development N grew with N: an unbounded
    input, paid on every call, forever. Article III.3 says the check precedes the
    commit; that applied to agent budgets but never to our own token spend.

    And sending the tail of a list invites extending it. In the live world 9 of 51
    developments were variants of one theme, because each prompt showed the model
    eight of them and asked for another. So the sample is spread across distinct
    families rather than being the most recent slice, and a family that has taken
    over is named outright so it can be avoided.
    """
    seen: dict[str, list] = {}
    for name in reversed(existing):                # newest first
        name = str(name)                           # coerce ONCE, not half-way down
        seen.setdefault(name.split("_")[0], []).append(name)
    # Round-robin across families, smallest first: everyone gets a first entry before
    # anyone gets a second. Filling the remaining room newest-first would undo the whole
    # point — the dominant family is also the most recent, so it walks straight back in.
    # and no family may occupy more than its equal share of the room, so a catalogue
    # of 21 themes shows 21 themes rather than one theme nine times.
    share = max(1, cap // max(1, len(seen)))
    queues = [q[:share] for _, q in sorted(seen.items(), key=lambda kv: len(kv[1]))]
    spread = []
    while queues and len(spread) < cap:
        for q in queues:
            if q:
                spread.append(q.pop(0))
                if len(spread) >= cap:
                    break
        queues = [q for q in queues if q]
    sample = ", ".join(spread)
    if len(existing) > len(spread):
        sample += f" (+{len(existing) - len(spread)} more)"
    avoid = ""
    if existing:
        fam, n = max(((f, len(q)) for f, q in seen.items()), key=lambda kv: kv[1])
        if n >= 3 and n / len(existing) >= 0.15:
            avoid = (f" The catalogue already has {n} '{fam}_*' developments — do NOT "
                     f"invent another variant of that theme; pick an unexplored one.")
    return sample, avoid


LAST_PROPOSAL: dict = {"ok": None, "why": ""}      # why the last proposal came to nothing


def propose_development(situation: str, knowledge: list, existing: list) -> dict | None:
    """The Governor invents a new development using ingested knowledge. Returns
    {name, cost:{food,wood,gold}, kind, value, resource, rank, why} constrained to the
    machine-usable effect vocabulary — or None (no model / bad output), so the caller
    can fall back to a template proposal."""
    if not _deepseek_available():
        LAST_PROPOSAL.update(ok=False, why="no model configured")
        return None
    import json as _json
    facts = clip_join("facts", "fact",
                      (f"{k['topic']}: {k['fact']}" for k in knowledge[:5])) or "none yet"
    sample, avoid = catalogue_digest(existing)
    prompt = (
        f"Situation: {clip('situation', situation)}\n"
        f"Knowledge the settlement has ingested: {facts}\n"
        f"Existing developments: {clip('sample', sample)}\n\n"
        "Invent ONE new Age-of-Empires-style development (building or technology) that this "
        f"settlement could adopt, inspired by the knowledge if relevant.{avoid} "
        "Reply with STRICT JSON "
        "only, no prose: {\"name\": str (snake_case, new, not in existing), "
        "\"cost\": {\"food\": int, \"wood\": int, \"gold\": int}, "
        "\"kind\": one of [\"yield_pct\",\"all_yield_pct\",\"pop_cap\"], "
        "\"value\": int (5-40 for pct kinds, 1-4 for pop_cap), "
        "\"resource\": one of [\"food\",\"wood\",\"gold\"] (only for yield_pct, else \"\"), "
        "\"rank\": int 2-4 (higher = grander), \"why\": one short sentence}"
    )
    try:
        out = _chat([{"role": "user", "content": prompt}], 800, 0.8, "dev-proposal")
        m = re.search(r"\{.*\}", out or "", re.S)  # prose or a code fence around the object
        d = _json.loads(m.group(0)) if m else {}
        if d.get("kind") not in ("yield_pct", "all_yield_pct", "pop_cap"):
            LAST_PROPOSAL.update(ok=False, why="the reply held no usable development"
                                 + ("" if out else " (it was empty)"))
            return None
        LAST_PROPOSAL.update(ok=True, why="")
        return d
    except Exception as e:                        # noqa: BLE001 — the caller falls back
        LAST_PROPOSAL.update(ok=False, why=f"model call failed: {type(e).__name__}: {str(e)[:120]}")
        return None


def retrospective(digest: dict, prior_lessons: list) -> list[str]:
    """The Chief Governor looks back over a run and distills 1-3 LESSONS — strategy,
    not numbers ("what worked, what wasted budget"). Model-driven when available;
    a rule-based distillation otherwise, so learning never stops.

    digest: situation, progress, side_effects, waste, cap_hits, reaps, promotions,
            best_resource, yields, spend_ratio, trigger."""
    if _deepseek_available():
        prior = clip_join("prior", "lesson",
                          (x["lesson"] for x in prior_lessons[:3])) or "none yet"
        prompt = (
            f"You are the Chief Governor reviewing a completed run of an Age-of-Empires-style "
            f"agent settlement.\nRun digest: {clip('digest', digest)}\n"
            f"Lessons already known: {prior}\n\n"
            "Write 1-3 NEW strategic lessons for future generations — what worked, what wasted "
            "budget, what to do differently. Do not repeat known lessons. Each lesson one "
            "sentence, imperative voice. Reply with ONLY the lessons, one per line, no numbering."
        )
        try:
            out = _chat([{"role": "user", "content": prompt}], 500, 0.4, "retrospective")
            lessons = [ln.strip(" -•") for ln in out.splitlines() if ln.strip()]
            if lessons:
                return lessons[:3]
        except Exception:
            pass
    # Rule-based fallback: distill from the digest's hard numbers.
    lessons = []
    if digest.get("best_resource"):
        y = digest.get("yields", {})
        lessons.append(f"Prioritise {digest['best_resource']} early — it has paid best "
                       f"(avg {y.get(digest['best_resource'], '?')}/round); build its camp first.")
    if digest.get("waste", 0) > 0:
        lessons.append(f"{digest['waste']} build attempts failed for lack of resources — "
                       "check affordability before proposing builds.")
    if digest.get("cap_hits", 0) > 0:
        lessons.append("Spawning hit the compute cap — retire spent agents sooner or "
                       "raise the cap before staffing up.")
    if digest.get("reaps", 0) > 0 and digest.get("promotions", 0) == 0:
        lessons.append("A whole generation retired without a single promotion — "
                       "keep agents on high-yield resources so careers can mature.")
    if not lessons:
        lessons.append(f"Run reached {digest.get('progress', '?')}% with "
                       f"{digest.get('side_effects', 0)} side-effects — steady economy; "
                       "repeat the build order and push the Age-up earlier.")
    return lessons[:3]


def research(topic: str) -> str | None:
    """External knowledge for the anchor (Article VI). Uses the model's knowledge; returns
    a concise fact, or None if no model is configured. The caller records the source and
    never executes the result."""
    if not _deepseek_available():
        return None
    try:
        return _chat([{"role": "user", "content":
                       f"In one sentence, give a useful factual note about: "
                       f"{clip('topic', topic)}"}],
                     400, 0.3, "research") or None
    except Exception:
        return None


def choose_resource(index: int, world: dict) -> str:
    """Which resource should villager #index gather? Model when available; any API
    problem falls back to the rule — a brain hiccup must never stall the fleet."""
    if _deepseek_available():
        try:
            return _deepseek_choose_resource(index, world)
        except Exception:
            pass
    # Rule-based: cover all three resources round-robin, then bias toward whatever is
    # scarcest relative to the age-up cost.
    return RESOURCES[index % len(RESOURCES)]


def should_advance(world: dict, cost: dict) -> bool:
    """Should the herald propose advancing the Age now? Falls back to the rule on any
    API problem."""
    if _deepseek_available():
        try:
            return _deepseek_should_advance(world, cost)
        except Exception:
            pass
    return world["food"] >= cost["food"] and world["gold"] >= cost["gold"]


# ── model policy (used when a provider is configured) ─────────────────────────

def _deepseek_choose_resource(index: int, world: dict) -> str:
    prompt = (f"Age of Empires economy. Current stockpile: {world}. "
              f"You command villager #{index}. Reply with exactly one word — the resource "
              f"to gather: food, wood, or gold. Balance the economy toward advancing the Age.")
    out = _chat([{"role": "user", "content": prompt}], 200, 0.3, "choose-resource").lower()
    for r in RESOURCES:                     # tolerate prose around the answer
        if r in out.split() or out == r:
            return r
    return next((r for r in RESOURCES if r in out), RESOURCES[index % len(RESOURCES)])


def _deepseek_should_advance(world: dict, cost: dict) -> bool:
    if world["food"] < cost["food"] or world["gold"] < cost["gold"]:
        return False  # never propose an advance we can't afford
    prompt = (f"Age of Empires. Stockpile: {world}. Advancing costs {cost}. "
              f"Is now a good time to advance the Age? Reply yes or no.")
    out = _chat([{"role": "user", "content": prompt}], 200, 0.3, "should-advance").lower()
    return out.startswith("y") or ("yes" in out and "no" not in out.split())
