"""Self-serve ownership: claim a fresh Phoenix, log in, bring your own model key.

Off unless SELF_SERVE=1. When on, the instance is PRIVATE: every page and API needs
the owner's session, except /healthz and the setup and login pages themselves.

  1. First boot: the instance is unclaimed. It prints a one-time setup code to the log
     (or takes SETUP_CODE from the environment, for a host that provisions instances).
  2. /setup: whoever holds the code sets the owner password. The code then stops working.
  3. /login: the password opens a session cookie (HttpOnly, SameSite=Strict, 14 days).
  4. /account: the owner pastes their own model endpoint, key and model, tests it, and
     can log out every session.

The record of all this is owner.json in the data directory, mode 600. The password is
stored as an scrypt hash and sessions as sha256 hashes; the model key is stored as
given, because the brain must send it.
"""
import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time

import anchor

ON = os.environ.get("SELF_SERVE", "").strip() == "1"
PATH = os.path.join(anchor._DATA_DIR, "owner.json")
COOKIE = "phx_session"
SESSION_S = 14 * 24 * 3600
MIN_PASSWORD = 12
OPEN_PATHS = ("/healthz", "/setup", "/login", "/api/owner/claim", "/api/owner/login")
MODEL_ENV = {"base_url": "BRAIN_BASE_URL", "key": "BRAIN_API_KEY", "model": "BRAIN_MODEL"}

_LOCK = threading.Lock()
_FAILS: dict = {}          # ip -> [timestamps of failed attempts]
_FAIL_WINDOW_S = 300
_FAIL_MAX = 5              # per ip per window
_FAIL_MAX_ALL = 30         # whole instance per window — a spread-out guess still stops


# ── the record ───────────────────────────────────────────────────────────────
def _load() -> dict:
    try:
        with open(PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(d, f)
    os.replace(tmp, PATH)


def claimed() -> bool:
    return bool(_load().get("pw"))


def _hash_pw(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return salt.hex() + "$" + h.hex()


def _pw_ok(pw: str, stored: str) -> bool:
    salt, _, want = stored.partition("$")
    got = _hash_pw(pw, bytes.fromhex(salt)).partition("$")[2]
    return hmac.compare_digest(got, want)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def setup_code() -> str:
    """The code that claims an unclaimed instance: SETUP_CODE if the host set one,
    otherwise one made on first boot and kept until the instance is claimed."""
    env = os.environ.get("SETUP_CODE", "").strip()
    if env:
        return env
    with _LOCK:
        d = _load()
        if not d.get("setup_code"):
            d["setup_code"] = secrets.token_urlsafe(12)
            _save(d)
        return d["setup_code"]


def boot() -> None:
    """At process start: put the owner's saved model settings into the environment the
    brain reads on every call, and print the setup code while the instance is unclaimed."""
    if not ON:
        return
    _apply_model(_load().get("model") or {})
    if not claimed():
        print(f"[self-serve] unclaimed — open /setup and enter the setup code: {setup_code()}",
              file=sys.stderr, flush=True)


def _apply_model(m: dict) -> None:
    for k, env in MODEL_ENV.items():
        if m.get(k):
            os.environ[env] = m[k]
        elif m:                                 # a saved config replaces the whole set
            os.environ.pop(env, None)


# ── rate limit on guesses ────────────────────────────────────────────────────
def _ip(h) -> str:
    return h.headers.get("X-Forwarded-For", "").split(",")[0].strip() or h.client_address[0]


def _limited(ip: str) -> bool:
    now = time.time()
    with _LOCK:
        for k in list(_FAILS):
            _FAILS[k] = [t for t in _FAILS[k] if now - t < _FAIL_WINDOW_S]
            if not _FAILS[k]:
                del _FAILS[k]
        total = sum(len(v) for v in _FAILS.values())
        return len(_FAILS.get(ip, [])) >= _FAIL_MAX or total >= _FAIL_MAX_ALL


def _failed(ip: str) -> None:
    with _LOCK:
        _FAILS.setdefault(ip, []).append(time.time())


# ── sessions ─────────────────────────────────────────────────────────────────
def _cookie(h) -> str:
    for part in h.headers.get("Cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE:
            return v
    return ""


def authed(h) -> bool:
    tok = _cookie(h)
    if not tok:
        return False
    exp = _load().get("sessions", {}).get(_sha(tok), 0)
    return exp > time.time()


def _new_session(h) -> str:
    tok = secrets.token_urlsafe(32)
    now = time.time()
    with _LOCK:
        d = _load()
        live = {k: v for k, v in d.get("sessions", {}).items() if v > now}
        live[_sha(tok)] = now + SESSION_S
        d["sessions"] = live
        _save(d)
    secure = "; Secure" if h.headers.get("X-Forwarded-Proto", "") == "https" else ""
    return f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_S}{secure}"


def _drop_sessions(only: str = "") -> None:
    with _LOCK:
        d = _load()
        s = d.get("sessions", {})
        if only:
            s.pop(_sha(only), None)
        else:
            s = {}
        d["sessions"] = s
        _save(d)


# ── HTTP ─────────────────────────────────────────────────────────────────────
def _reply(h, code: int, body, ctype="application/json", headers=()):
    payload = (json.dumps(body) if isinstance(body, dict) else body).encode()
    try:
        h.send_response(code)
        h.send_header("Content-Type", ctype)
        h.send_header("Cache-Control", "no-store")
        for k, v in headers:
            h.send_header(k, v)
        h.send_header("Content-Length", str(len(payload)))
        h.end_headers()
        h.wfile.write(payload)
    except (BrokenPipeError, ConnectionResetError):
        pass
    return True


def _redirect(h, to: str):
    return _reply(h, 302, "", "text/plain", [("Location", to)])


def handle_get(h, page) -> bool:
    """Answer the request if ownership decides it; return False to let the console serve
    it. `page` wraps HTML in the house palette."""
    path = h.path.split("?", 1)[0]
    if path == "/healthz":
        return False
    if not claimed():
        if path == "/setup":
            return _reply(h, 200, page(SETUP_HTML), "text/html; charset=utf-8")
        if path.startswith("/api/"):
            return _reply(h, 401, {"error": "this Phoenix is not set up yet", "needs": "setup"})
        return _redirect(h, "/setup")
    if path in ("/setup", "/login"):
        if path == "/setup" or authed(h):
            return _redirect(h, "/" if authed(h) else "/login")
        return _reply(h, 200, page(LOGIN_HTML), "text/html; charset=utf-8")
    if not authed(h):
        if path.startswith("/api/"):
            return _reply(h, 401, {"error": "log in first", "needs": "login"})
        return _redirect(h, "/login")
    if path == "/account":
        return _reply(h, 200, page(ACCOUNT_HTML), "text/html; charset=utf-8")
    if path == "/api/owner/model":
        m = _load().get("model") or {}
        key = m.get("key", "")
        return _reply(h, 200, {"base_url": m.get("base_url", ""), "model": m.get("model", ""),
                               "key_set": bool(key), "key_hint": ("…" + key[-4:]) if len(key) > 8 else "",
                               "active": _active_model()})
    return False


def _active_model() -> str:
    import brain
    return brain.brain_name()


def handle_post(h) -> bool:
    """The owner's own endpoints. Return False for every other path: the caller then
    serves it if `authed(h)`."""
    path = h.path.split("?", 1)[0]
    if not path.startswith("/api/owner/"):
        return False
    body = h._read_json()
    ip = _ip(h)
    if path == "/api/owner/claim":
        if claimed():
            return _reply(h, 409, {"error": "this Phoenix already has an owner — log in instead"})
        if _limited(ip):
            return _reply(h, 429, {"error": "too many wrong codes — wait five minutes"})
        if not hmac.compare_digest(str(body.get("code", "")).strip(), setup_code()):
            _failed(ip)
            return _reply(h, 403, {"error": "that setup code is not right"})
        pw = str(body.get("password", ""))
        if len(pw) < MIN_PASSWORD:
            return _reply(h, 400, {"error": f"use a password of at least {MIN_PASSWORD} characters"})
        with _LOCK:
            d = _load()
            if d.get("pw"):                       # lost a race with another claim
                return _reply(h, 409, {"error": "this Phoenix already has an owner"})
            d["pw"] = _hash_pw(pw)
            d["claimed_at"] = int(time.time())
            d.pop("setup_code", None)
            _save(d)
        anchor_log("owner claimed this instance")
        return _reply(h, 200, {"ok": True, "next": "/account"}, headers=[("Set-Cookie", _new_session(h))])
    if path == "/api/owner/login":
        if _limited(ip):
            return _reply(h, 429, {"error": "too many wrong passwords — wait five minutes"})
        stored = _load().get("pw", "")
        if not stored or not _pw_ok(str(body.get("password", "")), stored):
            _failed(ip)
            return _reply(h, 403, {"error": "wrong password"})
        return _reply(h, 200, {"ok": True}, headers=[("Set-Cookie", _new_session(h))])
    if not authed(h):
        return _reply(h, 401, {"error": "log in first", "needs": "login"})
    gone = [("Set-Cookie", f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")]
    if path == "/api/owner/logout":
        _drop_sessions(_cookie(h))
        return _reply(h, 200, {"ok": True}, headers=gone)
    if path == "/api/owner/logout-all":
        _drop_sessions()
        anchor_log("owner logged out every session")
        return _reply(h, 200, {"ok": True}, headers=gone)
    if path == "/api/owner/password":
        d = _load()
        if not _pw_ok(str(body.get("current", "")), d.get("pw", "")):
            _failed(ip)
            return _reply(h, 403, {"error": "the current password is wrong"})
        new = str(body.get("password", ""))
        if len(new) < MIN_PASSWORD:
            return _reply(h, 400, {"error": f"use a password of at least {MIN_PASSWORD} characters"})
        with _LOCK:
            d = _load()
            d["pw"], d["sessions"] = _hash_pw(new), {}
            _save(d)
        anchor_log("owner changed the password; every session ended")
        return _reply(h, 200, {"ok": True}, headers=[("Set-Cookie", _new_session(h))])
    if path == "/api/owner/model":
        base = str(body.get("base_url", "")).strip()[:300]
        model = str(body.get("model", "")).strip()[:200]
        key = str(body.get("key", "")).strip()[:500]
        if base and not base.startswith(("https://", "http://")):
            return _reply(h, 400, {"error": "the endpoint must start with https://"})
        with _LOCK:
            d = _load()
            old = d.get("model") or {}
            m = {"base_url": base, "model": model, "key": key or old.get("key", "")}
            if body.get("clear"):
                m = {"base_url": "", "model": "", "key": ""}
            d["model"] = m
            _save(d)
        _apply_model(m)
        anchor_log(f"owner set the model to {model or '(default)'} at {base or '(default endpoint)'}")
        return _reply(h, 200, {"ok": True, "active": _active_model()})
    return _reply(h, 404, {"error": "no such owner action"})


def anchor_log(text: str) -> None:
    """Ownership changes go in the permanent record, like every other human act."""
    try:
        anchor.record(-1, "owner", text)
    except Exception:                             # noqa: BLE001 — the record is best-effort here
        pass


# A page served while the owner is logged in gets this: a session that ends mid-page
# sends the next request to /login instead of the console's token prompt.
PAGE_SCRIPT = ("<script>(()=>{const f=window.fetch;window.fetch=async(...a)=>{const r=await f(...a);"
               "if(r.status===401){try{const j=await r.clone().json();if(j.needs==='login'||j.needs==='setup')"
               "{location.href='/login';return new Promise(()=>{})}}catch(e){}}return r}})()</script>"
               "<a href=/account style=\"position:fixed;right:12px;bottom:12px;z-index:40;font:12px ui-monospace,"
               "monospace;color:var(--dim,#a89878);background:var(--bg,#120d08);border:1px solid var(--line,#3a2e1e);"
               "border-radius:6px;padding:4px 8px;text-decoration:none\">account</a>")


_CSS = """<style>
/*TOKENS*/
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:14px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
main{max-width:520px;margin:48px auto;padding:0 16px}
h1{font-size:18px;font-weight:500;margin:0 0 8px}h2{font-size:14px;font-weight:500;margin:32px 0 8px}
p{color:var(--dim);margin:0 0 16px}
label{display:block;margin:12px 0 4px;color:var(--dim);font-size:12px}
input,select{width:100%;background:#0e0a05;color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:8px;font:inherit}
button{margin-top:16px;background:var(--gold);color:var(--bg);border:0;border-radius:6px;padding:8px 16px;font:inherit;cursor:pointer}
button.quiet{background:none;color:var(--dim);border:1px solid var(--line)}
.msg{min-height:20px;margin-top:12px;font-size:12px}.msg.bad{color:#e07a5f}.msg.good{color:var(--gold)}
a{color:var(--gold)}
</style>"""

_JS = """<script>
const $=id=>document.getElementById(id);
async function call(path,body,msg){const m=$(msg);m.className='msg';m.textContent='…';
 try{const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});
 const j=await r.json().catch(()=>({}));if(!r.ok){m.className='msg bad';m.textContent=j.error||('error '+r.status);return null}
 m.className='msg good';m.textContent='done';return j}catch(e){m.className='msg bad';m.textContent='no answer from the server';return null}}
</script>"""

SETUP_HTML = f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Set up Phoenix</title>{_CSS}
<main><h1>Set up your Phoenix</h1>
<p>This Phoenix has no owner yet. Enter the setup code from the server log (or from your
welcome email), then choose the password you will log in with.</p>
<form id=f><label for=code>Setup code</label><input id=code autocomplete=off required>
<label for=pw>Password (at least {MIN_PASSWORD} characters)</label><input id=pw type=password autocomplete=new-password minlength={MIN_PASSWORD} required>
<label for=pw2>Password again</label><input id=pw2 type=password autocomplete=new-password required>
<button>Claim this Phoenix</button><div id=m class=msg role=status></div></form></main>
{_JS}<script>
$('f').onsubmit=async e=>{{e.preventDefault();
 if($('pw').value!==$('pw2').value){{$('m').className='msg bad';$('m').textContent='the two passwords differ';return}}
 const j=await call('/api/owner/claim',{{code:$('code').value,password:$('pw').value}},'m');if(j)location.href=j.next}};
</script></html>"""

LOGIN_HTML = f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Log in to Phoenix</title>{_CSS}
<main><h1>Log in</h1><p>This Phoenix is private.</p>
<form id=f><label for=pw>Password</label><input id=pw type=password autocomplete=current-password required autofocus>
<button>Log in</button><div id=m class=msg role=status></div></form></main>
{_JS}<script>
$('f').onsubmit=async e=>{{e.preventDefault();if(await call('/api/owner/login',{{password:$('pw').value}},'m'))location.href='/'}};
</script></html>"""

ACCOUNT_HTML = f"""<!doctype html><html lang=en><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>Your Phoenix — account</title>{_CSS}
<main><h1>Your Phoenix</h1>
<p>Phoenix calls a model for every agent decision. Use your own key: the calls and their cost are yours.
Without a model, the agents follow fixed rules. <a href=/>Open the console</a></p>

<h2>Model</h2>
<p id=active>Active model: …</p>
<form id=mf>
<label for=preset>Provider</label>
<select id=preset><option value="">Choose…</option>
<option value="https://api.deepseek.com">DeepSeek</option>
<option value="https://api.openai.com/v1">OpenAI</option>
<option value="https://api.anthropic.com/v1">Anthropic</option>
<option value="https://openrouter.ai/api/v1">OpenRouter</option>
<option value="https://api.ripaplatform.com/v1">Ripa gateway</option>
<option value="custom">Other OpenAI-compatible endpoint</option></select>
<label for=base>Endpoint</label><input id=base placeholder="https://…" autocomplete=off>
<label for=key>API key</label><input id=key type=password autocomplete=off placeholder="paste your key">
<label for=model>Model name (blank for the provider's default)</label><input id=model autocomplete=off>
<button>Save model</button> <button type=button class=quiet id=test>Test it</button>
<div id=mm class=msg role=status></div></form>

<h2>Password</h2>
<form id=pf><label for=cur>Current password</label><input id=cur type=password autocomplete=current-password required>
<label for=npw>New password</label><input id=npw type=password autocomplete=new-password minlength={MIN_PASSWORD} required>
<button>Change password</button><div id=pm class=msg role=status></div></form>

<h2>Sessions</h2>
<p>Lost a device? End every session, this one included.</p>
<button class=quiet id=out>Log out</button> <button class=quiet id=outall>Log out everywhere</button>
<div id=sm class=msg role=status></div></main>
{_JS}<script>
async function load(){{const r=await fetch('/api/owner/model');if(!r.ok)return;const j=await r.json();
 $('base').value=j.base_url;$('model').value=j.model;$('key').placeholder=j.key_set?('saved '+j.key_hint+' — leave blank to keep'):'paste your key';
 $('active').textContent='Active model: '+j.active}}
$('preset').onchange=()=>{{const v=$('preset').value;if(v&&v!=='custom')$('base').value=v;if(v==='custom'){{$('base').value='';$('base').focus()}}}};
$('mf').onsubmit=async e=>{{e.preventDefault();
 if(await call('/api/owner/model',{{base_url:$('base').value,key:$('key').value,model:$('model').value}},'mm')){{$('key').value='';load()}}}};
$('test').onclick=async()=>{{const j=await call('/api/models/test',{{target:'primary'}},'mm');if(!j)return;
 $('mm').className='msg '+(j.ok?'good':'bad');$('mm').textContent=j.ok?('it works: '+j.model+' answered'+(j.latency_ms?(' in '+(j.latency_ms/1000).toFixed(1)+'s'):'')):('it failed: '+(j.error||'no reply'))}};
$('pf').onsubmit=async e=>{{e.preventDefault();if(await call('/api/owner/password',{{current:$('cur').value,password:$('npw').value}},'pm')){{$('cur').value='';$('npw').value=''}}}};
$('out').onclick=async()=>{{if(await call('/api/owner/logout',{{}},'sm'))location.href='/login'}};
$('outall').onclick=async()=>{{if(await call('/api/owner/logout-all',{{}},'sm'))location.href='/login'}};
load();
</script></html>"""
