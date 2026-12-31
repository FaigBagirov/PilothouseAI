"""Web Push for the web interface (RFC 8030 + RFC 8291 aes128gcm + RFC 8292 VAPID), built on the `cryptography` package only.

Files next to this module (both git-ignored, never logged):
  push_vapid.json  VAPID key pair, created once   {"private": b64url(32 bytes), "public": b64url(65 bytes)}
  push_subs.json   subscriptions                  {endpoint: {"keys": {"p256dh", "auth"}, "prefs": {...}, "ua": str, "ts": float}}

Endpoints (behind the login like every /api/ route): GET /api/push/key, POST /api/push/subscribe | unsubscribe | prefs | test.
`emit()` is the one entry point for the server: it de-duplicates by key and sends to every subscription whose prefs allow the type.
"""
import asyncio
import base64
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import APIRouter, HTTPException, Request

HERE = Path(__file__).parent
VAPID_FILE = Path(os.environ.get("PUSH_VAPID_FILE") or HERE / "push_vapid.json")
SUBS_FILE = Path(os.environ.get("PUSH_SUBS_FILE") or HERE / "push_subs.json")
VAPID_SUBJECT = os.environ.get("PUSH_VAPID_SUBJECT", "mailto:admin@localhost.invalid")
TYPES = ("approvals", "spawn", "turn", "errors")
DEFAULT_PREFS = {"approvals": True, "spawn": True, "turn": False, "errors": True}
PUSH_HOSTS = ("googleapis.com", "mozilla.com", "push.apple.com", "windows.com", "microsoft.com")   # known browser push services (SSRF guard); PUSH_EXTRA_HOSTS adds more, comma separated
_lock = threading.Lock()


def _endpoint_ok(ep: str) -> bool:
    if os.environ.get("PUSH_ALLOW_LOCAL") and ep.startswith("http://127.0.0.1"):
        return True
    u = urlsplit(ep)
    host = (u.hostname or "").lower()
    extra = tuple(h.strip().lower() for h in os.environ.get("PUSH_EXTRA_HOSTS", "").split(",") if h.strip())
    return u.scheme == "https" and bool(host) and len(ep) <= 1000 and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS + extra)


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ------------------------------------------------------------------ keys and subscriptions
def _write(path: Path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def vapid_keys():
    """-> (EllipticCurvePrivateKey, public key b64url). Generated on first use."""
    with _lock:
        try:
            d = json.loads(VAPID_FILE.read_text(encoding="utf-8"))
            priv = ec.derive_private_key(int.from_bytes(unb64u(d["private"]), "big"), ec.SECP256R1())
            return priv, d["public"]
        except Exception:
            pass
        priv = ec.generate_private_key(ec.SECP256R1())
        pub = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        _write(VAPID_FILE, {"private": b64u(priv.private_numbers().private_value.to_bytes(32, "big")), "public": b64u(pub)})
        return priv, b64u(pub)


def load_subs() -> dict:
    try:
        d = json.loads(SUBS_FILE.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _clean_prefs(p) -> dict:
    out = dict(DEFAULT_PREFS)
    if isinstance(p, dict):
        for k in TYPES:
            if k in p:
                out[k] = bool(p[k])
    return out


# ------------------------------------------------------------------ RFC 8291 encryption, RFC 8292 VAPID
def encrypt(plaintext: bytes, ua_public: bytes, auth: bytes, as_private=None, salt: bytes = None) -> bytes:
    """aes128gcm body of one Web Push message (a single record). as_private / salt are only given by the RFC test vector."""
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_public = as_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    secret = as_private.exchange(ec.ECDH(), ua_key)
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth, info=b"WebPush: info\x00" + ua_public + as_public).derive(secret)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    ct = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + ct


def decrypt(body: bytes, ua_private, auth: bytes) -> bytes:
    """Inverse of encrypt(); used by the self-test."""
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    as_public, ct = body[21:21 + idlen], body[21 + idlen:]
    ua_public = ua_private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    secret = ua_private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth, info=b"WebPush: info\x00" + ua_public + as_public).derive(secret)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    return pt.rstrip(b"\x00")[:-1] if pt.rstrip(b"\x00").endswith(b"\x02") else pt


def vapid_header(endpoint: str) -> str:
    priv, pub = vapid_keys()
    u = urlsplit(endpoint)
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": "%s://%s" % (u.scheme, u.netloc), "exp": int(time.time()) + 12 * 3600, "sub": VAPID_SUBJECT}, separators=(",", ":")).encode())
    r, s = decode_dss_signature(priv.sign((head + "." + claims).encode("ascii"), ec.ECDSA(hashes.SHA256())))
    jwt = head + "." + claims + "." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return "vapid t=%s, k=%s" % (jwt, pub)


def send_one(endpoint: str, sub: dict, payload: dict, ttl: int = 3600, urgency: str = "high") -> int:
    """-> HTTP status of the push service (201 = accepted); raises OSError-like errors for network problems."""
    body = encrypt(json.dumps(payload, ensure_ascii=False).encode("utf-8"), unb64u(sub["keys"]["p256dh"]), unb64u(sub["keys"]["auth"]))
    req = urllib.request.Request(endpoint, data=body, method="POST", headers={
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": urgency,
        "Authorization": vapid_header(endpoint)})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# ------------------------------------------------------------------ sending to all subscriptions
_sent = {}                 # dedup key -> time
_last_error = {"v": ""}    # last send problem, shown in the settings panel (no keys, no endpoints)


def _deliver(ptype: str, payload: dict, only: str = None) -> dict:
    subs = load_subs()
    res = {"sent": 0, "failed": 0, "gone": 0, "skipped": 0}
    dead = []
    for ep, sub in subs.items():
        if only and ep != only:
            continue
        if ptype != "test" and not _clean_prefs(sub.get("prefs")).get(ptype, False):
            res["skipped"] += 1
            continue
        try:
            code = send_one(ep, sub, payload)
        except Exception as e:
            res["failed"] += 1
            _last_error["v"] = "%s: %s" % (type(e).__name__, str(e)[:120])
            continue
        if code in (200, 201, 202):
            res["sent"] += 1
        elif code in (404, 410):
            res["gone"] += 1
            dead.append(ep)
        else:
            res["failed"] += 1
            _last_error["v"] = "push service answered HTTP %d" % code
    if dead:
        with _lock:
            cur = load_subs()
            for ep in dead:
                cur.pop(ep, None)
            _write(SUBS_FILE, cur)
    return res


async def emit(key: str, ptype: str, title: str, body: str, url: str = "/", tag: str = None) -> dict:
    """Send once per `key` (a request id, a session + turn time ...). Returns the delivery counts or {"dup": True}."""
    now = time.time()
    if key in _sent:
        return {"dup": True}
    _sent[key] = now
    if len(_sent) > 2000:
        for k in [k for k, t in _sent.items() if now - t > 86400][:1000]:
            _sent.pop(k, None)
    if not load_subs():
        return {"sent": 0}
    payload = {"type": ptype, "title": title[:120], "body": body[:300], "url": url, "tag": tag or key}
    return await asyncio.to_thread(_deliver, ptype, payload)


# ------------------------------------------------------------------ HTTP endpoints
router = APIRouter()


@router.get("/api/push/key")
async def push_key(request: Request):
    _, pub = vapid_keys()
    subs = load_subs()
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https" or request.url.hostname in ("localhost", "127.0.0.1", "::1")
    return {"public_key": pub, "subscriptions": len(subs), "secure": secure, "last_error": _last_error["v"]}


@router.post("/api/push/subscribe")
async def push_subscribe(request: Request):
    d = await request.json()
    sub = d.get("subscription") or {}
    ep, keys = str(sub.get("endpoint") or ""), sub.get("keys") or {}
    if not _endpoint_ok(ep) or not keys.get("p256dh") or not keys.get("auth"):
        raise HTTPException(400, "bad subscription")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(keys["p256dh"]))
        if len(unb64u(keys["auth"])) != 16:
            raise ValueError("auth")
    except Exception:
        raise HTTPException(400, "bad subscription keys")
    with _lock:
        cur = load_subs()
        cur[ep] = {"keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}, "prefs": _clean_prefs(d.get("prefs")),
                   "ua": str(request.headers.get("user-agent", ""))[:120], "ts": time.time()}
        _write(SUBS_FILE, cur)
    return {"ok": True, "subscriptions": len(cur)}


@router.post("/api/push/unsubscribe")
async def push_unsubscribe(request: Request):
    d = await request.json()
    with _lock:
        cur = load_subs()
        cur.pop(str(d.get("endpoint") or ""), None)
        _write(SUBS_FILE, cur)
    return {"ok": True, "subscriptions": len(cur)}


@router.post("/api/push/prefs")
async def push_prefs(request: Request):
    d = await request.json()
    ep = str(d.get("endpoint") or "")
    with _lock:
        cur = load_subs()
        if ep not in cur:
            raise HTTPException(404, "unknown subscription")
        cur[ep]["prefs"] = _clean_prefs(d.get("prefs"))
        _write(SUBS_FILE, cur)
    return {"ok": True}


@router.post("/api/push/test")
async def push_test(request: Request):
    d = await request.json()
    ep = str(d.get("endpoint") or "") or None
    if ep and ep not in load_subs():
        raise HTTPException(404, "this device is not subscribed")
    payload = {"type": "test", "title": "Test notification", "body": "Push works on this device.", "url": "/", "tag": "push-test-%d" % int(time.time())}
    return await asyncio.to_thread(_deliver, "test", payload, ep)
