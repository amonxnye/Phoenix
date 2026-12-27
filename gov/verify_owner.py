"""Self-serve ownership (gov/owner.py), end to end over HTTP.

Starts the real console as a subprocess with SELF_SERVE=1 on a fresh data directory,
then claims it, logs in and out, saves a model key, and restarts it to check that the
owner, the session and the model survive. No model call is made.

    python gov/verify_owner.py
"""
import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CODE = "verify-setup-code"
PW = "correct horse battery"
FAILS = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        FAILS.append(what)


class _NoFollow(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def start(data, port):
    env = dict(os.environ, SELF_SERVE="1", SETUP_CODE=CODE, GOV_DATA_DIR=data, PORT=str(port),
               HOST="127.0.0.1", IMPROVE="0", MECHANIC_WATCH="0")
    for k in ("BRAIN_API_KEY", "BRAIN_BASE_URL", "BRAIN_MODEL", "DEEPSEEK_API_KEY", "CONSOLE_TOKEN", "ADMIN_TOKEN"):
        env.pop(k, None)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "sim_console.py")], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            return p
        except Exception:                          # noqa: BLE001 — still booting
            time.sleep(0.2)
    p.kill()
    raise SystemExit("console did not start")


def main():
    data = tempfile.mkdtemp(prefix="phx-owner-")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"

    def req(path, body=None, jar=None):
        hs = [_NoFollow()] + ([urllib.request.HTTPCookieProcessor(jar)] if jar is not None else [])
        r = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json"})
        try:
            x = urllib.request.build_opener(*hs).open(r, timeout=30)
            return x.status, x.headers, x.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    p = start(data, port)
    try:
        print("unclaimed")
        s, h, _ = req("/")
        check(s == 302 and h["Location"] == "/setup", "a page sends a visitor to /setup")
        s, _, b = req("/api/state")
        check(s == 401 and b"setup" in b, "the API is closed")
        s, _, b = req("/healthz")
        check(s == 200 and json.loads(b).get("claimed") is False, "/healthz is open and says unclaimed")
        s, _, b = req("/setup")
        check(s == 200 and b"Claim this Phoenix" in b, "/setup is served")
        s, _, _ = req("/api/director", {})
        check(s == 401, "a power action is refused")
        s, _, _ = req("/api/owner/claim", {"code": "wrong", "password": PW})
        check(s == 403, "a wrong setup code is refused")
        s, _, _ = req("/api/owner/claim", {"code": CODE, "password": "short"})
        check(s == 400, "a short password is refused")

        print("claim")
        jar = http.cookiejar.CookieJar()
        s, h, _ = req("/api/owner/claim", {"code": CODE, "password": PW}, jar)
        sc = h["Set-Cookie"] or ""
        check(s == 200 and "HttpOnly" in sc and "SameSite=Strict" in sc, "the code claims it; the cookie is HttpOnly and SameSite=Strict")
        s, _, _ = req("/api/owner/claim", {"code": CODE, "password": "another long password"})
        check(s == 409, "a second claim is refused")
        stat = os.stat(os.path.join(data, "owner.json"))
        check(oct(stat.st_mode & 0o777) == "0o600", "owner.json is readable by the server user only")
        rec = open(os.path.join(data, "owner.json")).read()
        check(PW not in rec and "setup_code" not in rec, "the password is hashed and the code is gone")

        print("private")
        s, h, _ = req("/")
        check(s == 302 and h["Location"] == "/login", "a stranger is sent to /login")
        s, _, b = req("/api/state")
        check(s == 401 and b"login" in b, "a stranger gets 401 from the API")
        s, _, b = req("/", jar=jar)
        check(s == 200 and b"/account" in b, "the owner sees the console, with an account link")
        s, _, b = req("/account", jar=jar)
        check(s == 200 and b"Your Phoenix" in b, "the owner sees the account page")

        print("model")
        s, _, b = req("/api/owner/model", jar=jar)
        check(s == 200 and json.loads(b)["active"] == "rule-based", "no model yet: rule-based")
        s, _, b = req("/api/owner/model", {"base_url": "https://api.deepseek.com", "key": "sk-verify-123456789",
                                            "model": "deepseek-v4-flash"}, jar)
        check(s == 200 and json.loads(b)["active"] == "deepseek-v4-flash", "a saved model is active at once")
        s, _, b = req("/api/owner/model", jar=jar)
        j = json.loads(b)
        check(j["key_set"] and j["key_hint"] == "…6789" and b"sk-verify" not in b, "the key is never sent back")
        s, _, _ = req("/api/owner/model", {"base_url": "file:///etc/passwd"}, jar)
        check(s == 400, "a non-http endpoint is refused")
    finally:
        p.terminate()
        p.wait(10)

    print("restart")
    p = start(data, port)
    try:
        s, _, b = req("/api/owner/model", jar=jar)
        check(s == 200 and json.loads(b)["active"] == "deepseek-v4-flash", "the session and the model survive a restart")
        s, _, _ = req("/api/owner/login", {"password": "not the password"})
        check(s == 403, "a wrong password is refused")
        for _ in range(5):
            req("/api/owner/login", {"password": "not the password"})
        s, _, _ = req("/api/owner/login", {"password": PW})
        check(s == 429, "after 5 misses, logins wait five minutes")
        s, _, _ = req("/api/owner/logout-all", {}, jar)
        check(s == 200, "log out everywhere")
        s, _, _ = req("/", jar=jar)
        check(s == 302, "the old session no longer opens the console")
    finally:
        p.terminate()
        p.wait(10)

    print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
