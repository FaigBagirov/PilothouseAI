"""Second login factor for the web server's password login.

  * TOTP (RFC 6238: SHA-1, 6 digits, 30 s, +-1 step) implemented with hmac/hashlib only; 10 one-time backup codes (stored hashed);
  * passkeys (WebAuthn, attestation "none", ES256 / RS256) implemented with the `cryptography` package that the venv already has
    plus a tiny CBOR reader here; switched off by a feature check when `cryptography` is missing;
  * "remember this device for 30 days": signed httpOnly SameSite=Strict cookie, every device is in the store, so it can be revoked;
  * wrong codes are rate limited (5 per 10 minutes per client address).

2FA is OFF until the owner enrols it from the page. Storage: auth_2fa.json next to server.py (env WEB_SIMPLE_2FA_FILE overrides, for tests).
Secrets are returned only once, at enrolment (the TOTP secret for the QR code, the backup codes); no API returns them afterwards and nothing is logged.
The local-key access of server.py (X-Local-Key from 127.0.0.1) never reaches this code.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote, urlparse

import bindguard
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

try:                                              # feature check for passkeys
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.exceptions import InvalidSignature
    PASSKEYS_AVAILABLE = True
except Exception:                                 # pragma: no cover - depends on the venv
    PASSKEYS_AVAILABLE = False

STORE = Path(os.environ.get("WEB_SIMPLE_2FA_FILE") or (Path(__file__).parent / "auth_2fa.json"))
COOKIE = "w2fa_dev"
DEVICE_DAYS = 30
TICKET_TTL = 300
FAIL_LIMIT, FAIL_WINDOW = 5, 600
# Ceiling on wrong attempts from ALL callers together per FAIL_WINDOW. The per-client limit can be dodged by a caller that can
# change its key (with trusted_proxy on, any process on this computer may connect directly and send its own X-Forwarded-For).
# 50 = ten clients' worth of FAIL_LIMIT: far above what the owner of a single-user server mistypes in 10 minutes, while it caps
# a key-rotating attacker at 50 guesses per 10 minutes instead of an unlimited number. Cost: such an attacker can keep the login
# (not existing sessions) answering 429 for everyone; that is preferred over unlimited password guessing.
GLOBAL_FAIL_LIMIT = 50
GLOBAL_KEY = "*all*"             # reserved key in a fails dict: the time of every failure, whatever the client key
FAIL_KEYS_MAX = 1000             # hard cap on client keys kept in one fails dict (oldest evicted first), so memory stays bounded
# Peers whose X-Forwarded-For uvicorn applies when trusted_proxy is on: the loopback proxy, also as an IPv4-mapped address that a
# dual-stack bind (host "::") reports for an IPv4 connection. Other 127.x addresses are deliberately not listed.
FORWARDED_ALLOW_IPS = "127.0.0.1,::1,::ffff:127.0.0.1"
ISSUER = "Web Interface"

router = APIRouter()
_lock = threading.RLock()
_fails = {}                      # ip -> deque of failure times
_challenges = {}                 # purpose key -> {challenge, ts, ...} (in memory, single owner)
_ctx = {"secret": b"", "password": lambda: "", "make_token": None, "enabled": lambda: False, "check": None}


def init(jwt_secret, get_password, make_token, auth_enabled, check_password=None):
    """check_password(candidate) -> bool, when given, replaces the comparison with get_password() (used for hashed passwords)."""
    _ctx.update(secret=jwt_secret.encode("utf-8"), password=get_password, make_token=make_token, enabled=auth_enabled, check=check_password)


# ---------------------------------------------------------------- storage
def _load():
    try:
        d = json.loads(STORE.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}


def _save(d):
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    os.replace(tmp, STORE)


def _state():
    d = _load()
    d.setdefault("salt", secrets.token_hex(16))
    d.setdefault("dev_secret", secrets.token_hex(32))
    d.setdefault("totp", {})              # {"secret": b32, "enabled": bool, "pending": b32, "last_step": int}
    d.setdefault("backup", [])            # sha256 hex of salt+code
    d.setdefault("passkeys", [])          # {"id", "name", "cred", "key": {...}, "count", "created"}
    d.setdefault("devices", [])           # {"id", "ua", "created", "exp"}
    return d


def is_enabled():
    d = _load()
    return bool((d.get("totp") or {}).get("enabled") or d.get("passkeys"))


# ---------------------------------------------------------------- TOTP (RFC 6238)
def _hotp(secret_b32, counter):
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 15
    return "%06d" % ((struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1000000)


def totp_now(secret_b32, t=None):
    return _hotp(secret_b32, int((time.time() if t is None else t) // 30))


def totp_check(secret_b32, code, after_step=0, t=None):
    """-> matching time step or None. Steps already used (<= after_step) are refused, so one code works once."""
    code = "".join(ch for ch in str(code) if ch.isdigit())
    if len(code) != 6:
        return None
    now = int((time.time() if t is None else t) // 30)
    for step in (now - 1, now, now + 1):
        if step > after_step and hmac.compare_digest(_hotp(secret_b32, step), code):
            return step
    return None


def _hash_code(d, code):
    return hashlib.sha256((d["salt"] + code.strip().lower().replace(" ", "")).encode("utf-8")).hexdigest()


def _new_backup_codes(d):
    codes = ["%s-%s" % (secrets.token_hex(3), secrets.token_hex(3)) for _ in range(10)]
    d["backup"] = [_hash_code(d, c) for c in codes]
    return codes


def _check_second(d, code):
    """TOTP or backup code. Consumes what it accepts. Returns True/False (caller saves d)."""
    t = d["totp"]
    if t.get("enabled") and t.get("secret"):
        step = totp_check(t["secret"], code, int(t.get("last_step") or 0))
        if step:
            t["last_step"] = step
            return True
    h = _hash_code(d, str(code))
    for stored in list(d["backup"]):
        if hmac.compare_digest(stored, h):
            d["backup"].remove(stored)
            return True
    return False


# ---------------------------------------------------------------- rate limit, tickets, device cookie
def trusted_proxy():
    """[web] trusted_proxy (env WEB_TRUSTED_PROXY=1): a reverse proxy on this computer sets X-Forwarded-For. Off by default."""
    return os.environ.get("WEB_TRUSTED_PROXY", "0").strip().lower() in ("1", "true", "yes")


def forwarded(request):
    """True when the request carries a proxy header (X-Forwarded-For / Forwarded). A browser that connects directly never sends one."""
    return bool(request.headers.get("x-forwarded-for") or request.headers.get("forwarded"))


def client_key(request):
    """Rate-limit key of the caller: request.client.host. This code never parses X-Forwarded-For itself.
    server.py starts uvicorn with proxy_headers = [web] trusted_proxy and forwarded_allow_ips = loopback, so with the flag on
    uvicorn has already put the right-most untrusted X-Forwarded-For hop (the address the local proxy saw) into request.client;
    with the flag off request.client is the real peer.
    If the app is started another way (plain `uvicorn server:app` rewrites the client by default) and the flag is off, every request
    with a proxy header shares one bucket, so a caller cannot pick a fresh key per attempt by changing the header."""
    if not trusted_proxy() and forwarded(request):
        return "forwarded-untrusted"
    return request.client.host if request.client else "?"


_ip = client_key


def prune_fails(fails=None):
    """Forget keys whose failures are all older than the window (keeps the dict from growing without bound)."""
    f = _fails if fails is None else fails
    now = time.time()
    for k in list(f.keys()):
        q = f[k]
        while q and now - q[0] > FAIL_WINDOW:
            q.popleft()
        if not q:
            f.pop(k, None)


def _recent(f, key, now):
    q = f.get(key)
    while q and now - q[0] > FAIL_WINDOW:
        q.popleft()
    return len(q) if q else 0


def _limited(ip, fails=None):
    """True when this client key reached FAIL_LIMIT, or all callers together reached GLOBAL_FAIL_LIMIT, within FAIL_WINDOW."""
    f = _fails if fails is None else fails
    if len(f) > 500:
        prune_fails(f)
    now = time.time()
    return _recent(f, ip, now) >= FAIL_LIMIT or _recent(f, GLOBAL_KEY, now) >= GLOBAL_FAIL_LIMIT


def _fail(ip, fails=None):
    f = _fails if fails is None else fails
    now = time.time()
    f.setdefault(ip, deque()).append(now)
    f.setdefault(GLOBAL_KEY, deque()).append(now)
    if len(f) > FAIL_KEYS_MAX:
        prune_fails(f)
        if len(f) > FAIL_KEYS_MAX:             # still full of recent keys: drop those whose last failure is oldest
            for k in sorted((k for k in f if k != GLOBAL_KEY), key=lambda k: f[k][-1])[:len(f) - FAIL_KEYS_MAX]:
                f.pop(k, None)


def _guard(request):
    if _limited(_ip(request)):
        raise HTTPException(429, "Too many wrong codes. Try again in 10 minutes.")


def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(msg):
    return _b64(hmac.new(_ctx["secret"], msg.encode("utf-8"), hashlib.sha256).digest())


def make_ticket():
    body = _b64(json.dumps({"exp": int(time.time()) + TICKET_TTL, "n": secrets.token_hex(4)}).encode())
    return body + "." + _sign("ticket." + body)


def ticket_ok(ticket):
    try:
        body, sig = str(ticket).split(".", 1)
        if not hmac.compare_digest(sig, _sign("ticket." + body)):
            return False
        return json.loads(_unb64(body))["exp"] > time.time()
    except Exception:
        return False


def _dev_sig(d, exp, dev_id):
    return hmac.new(d["dev_secret"].encode(), ("%d.%s" % (exp, dev_id)).encode(), hashlib.sha256).hexdigest()


def device_ok(request):
    raw = request.cookies.get(COOKIE) or ""
    try:
        exp_s, dev_id, sig = raw.split(".")
        exp = int(exp_s)
    except ValueError:
        return False
    d = _load()
    if exp < time.time() or not d.get("dev_secret"):
        return False
    if not hmac.compare_digest(sig, _dev_sig(d, exp, dev_id)):
        return False
    return any(x.get("id") == dev_id for x in d.get("devices", []))


def _remember(request, response):
    with _lock:
        d = _state()
        dev_id = secrets.token_hex(8)
        exp = int(time.time()) + DEVICE_DAYS * 86400
        ua = (request.headers.get("user-agent") or "")[:80]
        d["devices"] = [x for x in d["devices"] if x.get("exp", 0) > time.time()][-19:]
        d["devices"].append({"id": dev_id, "ua": ua, "created": int(time.time()), "exp": exp})
        _save(d)
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, "%d.%s.%s" % (exp, dev_id, _dev_sig(d, exp, dev_id)), max_age=DEVICE_DAYS * 86400, httponly=True,
                        samesite="strict", secure=secure, path="/")


def _issue(request, remember):
    resp = JSONResponse({"ok": True, "auth_enabled": True, "token": _ctx["make_token"]()})
    if remember:
        _remember(request, resp)
    return resp


# ---------------------------------------------------------------- called by server.py after a correct password
def login_step1(request):
    """-> JSON for the login page: a token (no 2FA, or a remembered device) or a ticket for the second step."""
    if not is_enabled() or device_ok(request):
        return {"ok": True, "auth_enabled": True, "token": _ctx["make_token"]()}
    d = _load()
    return {"ok": True, "auth_enabled": True, "need_2fa": True, "ticket": make_ticket(),
            "methods": {"totp": bool((d.get("totp") or {}).get("enabled")), "passkey": bool(d.get("passkeys")) and PASSKEYS_AVAILABLE}}


def _login_phase(fn):
    """Login-page endpoints answer errors as {"error": text}, the shape index.html reads."""
    import functools

    @functools.wraps(fn)
    async def wrapper(request: Request):
        try:
            return await fn(request)
        except HTTPException as e:
            return JSONResponse(status_code=e.status_code, content={"ok": False, "error": e.detail})
    return wrapper


async def _json(request):
    try:
        d = await request.json()
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _need_auth_on():
    if not _ctx["enabled"]():
        raise HTTPException(409, "Password login is switched off on this server, so there is nothing to protect with a second factor.")


def _check_password_limited(request, request_data):
    """Password check for enrolment endpoints; wrong passwords count against the same rate limit."""
    _guard(request)
    try:
        _check_password(request_data)
    except HTTPException:
        _fail(client_key(request))
        raise


def _check_password(request_data):
    pw = str(request_data.get("password") or "")
    ok = _ctx["check"](pw) if _ctx["check"] else hmac.compare_digest(pw.encode("utf-8"), str(_ctx["password"]()).encode("utf-8"))
    if not ok:
        raise HTTPException(403, "Wrong password.")


@router.post("/api/auth/2fa/verify")
@_login_phase
async def verify(request: Request):
    """Second step of the login: the ticket from the password step plus a TOTP / backup code."""
    _guard(request)
    data = await _json(request)
    if not ticket_ok(data.get("ticket")):
        _fail(_ip(request))
        raise HTTPException(401, "The login step expired. Enter the password again.")
    with _lock:
        d = _state()
        ok = _check_second(d, data.get("code") or "")
        if ok:
            _save(d)
    if not ok:
        _fail(_ip(request))
        raise HTTPException(401, "Wrong code.")
    return _issue(request, bool(data.get("remember")))


@router.get("/api/auth/2fa/status")
async def status():
    _need_auth_on()
    d = _state()
    now = time.time()
    return {"enabled": is_enabled(), "totp": bool(d["totp"].get("enabled")), "backup_left": len(d["backup"]),
            "passkeys": [{"id": p["id"], "name": p.get("name") or "passkey", "created": p.get("created")} for p in d["passkeys"]],
            "devices": [{"id": x["id"], "ua": x.get("ua", ""), "created": x.get("created"), "exp": x.get("exp")} for x in d["devices"] if x.get("exp", 0) > now],
            "passkeys_available": PASSKEYS_AVAILABLE}


@router.post("/api/auth/2fa/totp/setup")
async def totp_setup(request: Request):
    """Starts enrolment: a new pending secret. Nothing is switched on until /confirm gets a current code. Needs the password."""
    _need_auth_on()
    _guard(request)
    _check_password_limited(request, await _json(request))
    with _lock:
        d = _state()
        if d["totp"].get("enabled"):
            raise HTTPException(409, "The authenticator is already on. Disable it first to enrol a new one.")
        sec = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        d["totp"]["pending"] = sec
        _save(d)
    label = quote("%s:owner" % ISSUER)
    return {"secret": sec, "uri": "otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=6&period=30" % (label, sec, quote(ISSUER))}


@router.post("/api/auth/2fa/totp/confirm")
async def totp_confirm(request: Request):
    _need_auth_on()
    _guard(request)
    data = await _json(request)
    _check_password_limited(request, data)
    with _lock:
        d = _state()
        sec = d["totp"].get("pending")
        step = totp_check(sec, data.get("code") or "") if sec else None
        if not step:
            _fail(_ip(request))
            raise HTTPException(400, "That code is not right. Check the clock of the phone and try the next code.")
        d["totp"] = {"secret": sec, "enabled": True, "last_step": step}
        codes = _new_backup_codes(d)
        _save(d)
    return {"ok": True, "backup_codes": codes}


@router.post("/api/auth/2fa/totp/disable")
async def totp_disable(request: Request):
    _need_auth_on()
    _guard(request)
    data = await _json(request)
    _check_password_limited(request, data)
    with _lock:
        d = _state()
        if not d["totp"].get("enabled"):
            raise HTTPException(409, "The authenticator is not on.")
        if not _check_second(d, data.get("code") or ""):
            _fail(_ip(request))
            raise HTTPException(403, "Wrong code.")
        d["totp"], d["backup"] = {}, []
        d["devices"] = []
        d["dev_secret"] = secrets.token_hex(32)
        _save(d)
    return {"ok": True}


@router.post("/api/auth/2fa/backup/regenerate")
async def backup_regenerate(request: Request):
    _need_auth_on()
    _guard(request)
    data = await _json(request)
    _check_password_limited(request, data)
    with _lock:
        d = _state()
        if not d["totp"].get("enabled"):
            raise HTTPException(409, "Backup codes belong to the authenticator, which is not on.")
        if not _check_second(d, data.get("code") or ""):
            _fail(_ip(request))
            raise HTTPException(403, "Wrong code.")
        codes = _new_backup_codes(d)
        _save(d)
    return {"ok": True, "backup_codes": codes}


@router.post("/api/auth/2fa/devices/forget")
async def devices_forget(request: Request):
    """'Forget all devices': every remember cookie stops working (the signing key changes too)."""
    _need_auth_on()
    data = await _json(request)
    with _lock:
        d = _state()
        if data.get("id"):
            d["devices"] = [x for x in d["devices"] if x.get("id") != data["id"]]
        else:
            d["devices"] = []
            d["dev_secret"] = secrets.token_hex(32)
        _save(d)
    return {"ok": True}


# ---------------------------------------------------------------- minimal CBOR reader (what WebAuthn needs)
def cbor_decode(buf, pos=0):
    ib = buf[pos]
    major, info = ib >> 5, ib & 31
    pos += 1
    if info < 24:
        val = info
    elif info in (24, 25, 26, 27):
        n = {24: 1, 25: 2, 26: 4, 27: 8}[info]
        val = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    else:
        raise ValueError("unsupported CBOR item")
    if major == 0:
        return val, pos
    if major == 1:
        return -1 - val, pos
    if major in (2, 3):
        b = bytes(buf[pos:pos + val])
        return (b if major == 2 else b.decode("utf-8")), pos + val
    if major == 4:
        out = []
        for _ in range(val):
            x, pos = cbor_decode(buf, pos)
            out.append(x)
        return out, pos
    if major == 5:
        out = {}
        for _ in range(val):
            k, pos = cbor_decode(buf, pos)
            v, pos = cbor_decode(buf, pos)
            out[k] = v
        return out, pos
    if major == 7 and info in (20, 21, 22):
        return {20: False, 21: True, 22: None}[info], pos
    raise ValueError("unsupported CBOR item")


# ---------------------------------------------------------------- passkeys (WebAuthn)
def _rp(request):
    h = request.headers.get("host") or ""
    return h if h.endswith("]") else h.rsplit(":", 1)[0]


def _check_client_data(raw_b64, kind, challenge, rp_id):
    cd = json.loads(_unb64(raw_b64))
    if cd.get("type") != kind:
        raise ValueError("wrong ceremony type")
    if not hmac.compare_digest(str(cd.get("challenge")), challenge):
        raise ValueError("challenge does not match")
    o = urlparse(str(cd.get("origin")))
    local = o.hostname in ("localhost", "127.0.0.1")
    if o.hostname != rp_id or not (o.scheme == "https" or (o.scheme == "http" and local)):
        raise ValueError("origin not accepted")
    return _unb64(raw_b64)


def _cose_to_store(cose):
    kty, alg = cose.get(1), cose.get(3)
    if kty == 2 and alg == -7 and cose.get(-1) == 1:
        return {"kty": 2, "alg": -7, "x": _b64(cose[-2]), "y": _b64(cose[-3])}
    if kty == 3 and alg == -257:
        return {"kty": 3, "alg": -257, "n": _b64(cose[-1]), "e": _b64(cose[-2])}
    raise ValueError("unsupported key type (need ES256 or RS256)")


def _verify_sig(key, signed, sig):
    if key["alg"] == -7:
        pub = ec.EllipticCurvePublicNumbers(int.from_bytes(_unb64(key["x"]), "big"), int.from_bytes(_unb64(key["y"]), "big"), ec.SECP256R1()).public_key()
        pub.verify(sig, signed, ec.ECDSA(hashes.SHA256()))
    else:
        pub = rsa.RSAPublicNumbers(int.from_bytes(_unb64(key["e"]), "big"), int.from_bytes(_unb64(key["n"]), "big")).public_key()
        pub.verify(sig, signed, padding.PKCS1v15(), hashes.SHA256())


def _prune_challenges():
    now = time.time()
    for k in [k for k, v in _challenges.items() if now - v["ts"] > 180]:
        _challenges.pop(k, None)
    while len(_challenges) > 200:
        _challenges.pop(next(iter(_challenges)), None)


def _need_passkeys():
    if not PASSKEYS_AVAILABLE:
        raise HTTPException(501, "Passkeys need the Python package 'cryptography' in the server's environment.")


@router.post("/api/auth/passkey/register/begin")
async def passkey_register_begin(request: Request):
    _need_auth_on()
    _need_passkeys()
    _guard(request)
    _check_password_limited(request, await _json(request))
    d = _state()
    rp = _rp(request)
    ch = _b64(secrets.token_bytes(32))
    cid = secrets.token_urlsafe(16)
    _prune_challenges()
    _challenges["reg:" + cid] = {"challenge": ch, "rp": rp, "ts": time.time()}
    return {"challenge_id": cid, "publicKey": {
        "challenge": ch, "rp": {"id": rp, "name": ISSUER}, "user": {"id": _b64(b"web-interface-owner"), "name": "owner", "displayName": "Owner"},
        "pubKeyCredParams": [{"type": "public-key", "alg": -7}, {"type": "public-key", "alg": -257}],
        "authenticatorSelection": {"residentKey": "preferred", "userVerification": "preferred"}, "attestation": "none", "timeout": 120000,
        "excludeCredentials": [{"type": "public-key", "id": p["cred"]} for p in d["passkeys"]]}}


@router.post("/api/auth/passkey/register/finish")
async def passkey_register_finish(request: Request):
    _need_auth_on()
    _need_passkeys()
    data = await _json(request)
    pend = _challenges.pop("reg:" + str(data.get("challenge_id") or ""), None)
    if not pend or time.time() - pend["ts"] > 180:
        raise HTTPException(400, "The registration expired. Start again.")
    try:
        cred = data["credential"]
        _check_client_data(cred["response"]["clientDataJSON"], "webauthn.create", pend["challenge"], pend["rp"])
        att, _ = cbor_decode(_unb64(cred["response"]["attestationObject"]))
        ad = att["authData"]
        if ad[:32] != hashlib.sha256(pend["rp"].encode()).digest() or not ad[32] & 1 or not ad[32] & 64:
            raise ValueError("authenticator data not accepted")
        ln = int.from_bytes(ad[53:55], "big")
        cred_id = ad[55:55 + ln]
        cose, _ = cbor_decode(ad, 55 + ln)
        key = _cose_to_store(cose)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, "Registration refused: %s" % e)
    with _lock:
        d = _state()
        cid = _b64(cred_id)
        if any(p["cred"] == cid for p in d["passkeys"]):
            raise HTTPException(409, "This passkey is already registered.")
        d["passkeys"].append({"id": secrets.token_hex(6), "name": (str(data.get("name") or "passkey")[:40]), "cred": cid, "key": key,
                              "count": int.from_bytes(ad[33:37], "big"), "created": int(time.time())})
        _save(d)
    return {"ok": True}


@router.post("/api/auth/passkey/remove")
async def passkey_remove(request: Request):
    _need_auth_on()
    data = await _json(request)
    _check_password_limited(request, data)
    with _lock:
        d = _state()
        d["passkeys"] = [p for p in d["passkeys"] if p["id"] != data.get("id")]
        _save(d)
    return {"ok": True}


@router.post("/api/auth/passkey/begin")
@_login_phase
async def passkey_login_begin(request: Request):
    _need_passkeys()
    _guard(request)
    data = await _json(request)
    if not ticket_ok(data.get("ticket")):
        _fail(_ip(request))
        raise HTTPException(401, "The login step expired. Enter the password again.")
    d = _load()
    if not d.get("passkeys"):
        raise HTTPException(409, "No passkey is registered.")
    rp = _rp(request)
    ch = _b64(secrets.token_bytes(32))
    cid = secrets.token_urlsafe(16)
    _prune_challenges()
    _challenges["login:" + cid] = {"challenge": ch, "rp": rp, "ts": time.time()}
    return {"challenge_id": cid, "publicKey": {"challenge": ch, "rpId": rp, "timeout": 120000, "userVerification": "preferred",
                          "allowCredentials": [{"type": "public-key", "id": p["cred"]} for p in d["passkeys"]]}}


@router.post("/api/auth/passkey/finish")
@_login_phase
async def passkey_login_finish(request: Request):
    _need_passkeys()
    _guard(request)
    data = await _json(request)
    if not ticket_ok(data.get("ticket")):
        _fail(_ip(request))
        raise HTTPException(401, "The login step expired. Enter the password again.")
    pend = _challenges.pop("login:" + str(data.get("challenge_id") or ""), None)
    if not pend or time.time() - pend["ts"] > 180:
        raise HTTPException(400, "The passkey step expired. Start again.")
    try:
        cred = data["credential"]
        resp = cred["response"]
        with _lock:
            d = _state()
            pk = next((p for p in d["passkeys"] if p["cred"] == cred["id"]), None)
            if not pk:
                raise ValueError("unknown passkey")
            cd_raw = _check_client_data(resp["clientDataJSON"], "webauthn.get", pend["challenge"], pend["rp"])
            ad = _unb64(resp["authenticatorData"])
            if ad[:32] != hashlib.sha256(pend["rp"].encode()).digest() or not ad[32] & 1:
                raise ValueError("authenticator data not accepted")
            count = int.from_bytes(ad[33:37], "big")
            if (count or pk["count"]) and count <= pk["count"]:
                raise ValueError("signature counter did not increase (cloned authenticator?)")
            _verify_sig(pk["key"], ad + hashlib.sha256(cd_raw).digest(), _unb64(resp["signature"]))
            pk["count"] = count
            _save(d)
    except Exception as e:
        _fail(_ip(request))
        reason = "signature invalid" if isinstance(e, InvalidSignature) else str(e)
        raise HTTPException(401, "Passkey refused: %s" % reason)
    return _issue(request, bool(data.get("remember")))
