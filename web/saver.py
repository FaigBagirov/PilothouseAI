"""Data saver for the polled JSON answers of the Claude page: ETag / 304 and thread deltas.

ETag / 304
  A polled answer carries an ETag of its stable content (clock-like fields such as `now` are left out). A poll that sends the same validator
  in If-None-Match gets an empty 304. The validator is a hash of: a random per-process salt, the auth context of the request (a hash of the
  login token; "-" with login off), the scope (which endpoint and which session) and the content. So a validator of session A never matches
  session B, a validator of another login never matches, and every validator of an earlier server process is unknown (answer: 200 full).
  A refreshed login token ([web] token_refresh_after) is another auth context, so the first poll after a refresh is a full answer.
  Answers say `Cache-Control: private, no-store`: no shared cache may keep them and the browser does not write them to its disk cache;
  the page keeps the validator itself (fetch with cache "no-store") and skips its redraw on 304.

Thread delta
  The page sends the ETag it holds and `delta=1`. If this process still has the item list that ETag stood for (same auth context, same
  scope), the answer carries only the items from the first difference on: {"delta": {"base", "drop", "keep", "total"}, "items": tail};
  the page rebuilds `items = held.items[drop:drop+keep] + tail` and checks that the length equals `total`. A delta is sent only when
    * the new list starts with an item of the held list (a sliding window drops items at the head: `drop`),
    * at least one item is kept unchanged, and
    * every held item after the kept part still exists in the new list (same id): an item that changed in place (a tool result that
      arrived late) is resent in the tail, but an item that is GONE (rewind, rollback, a forked or rotated transcript) makes the answer
      a full one, so the page reloads the whole thread.
  Anything else (unknown validator, other session, no common start, empty list) is a full answer. Items are compared by the sha256 of
  their canonical JSON (only digests and ids are kept, not the texts).
"""
import hashlib
import json
import os
import secrets
import threading

from fastapi.responses import Response

CACHE_CONTROL = "private, no-store"
_SALT = secrets.token_hex(16)            # per process: validators of an earlier process never match
_MAX_VALIDATORS = 16                     # If-None-Match entries looked at; a longer list is cut (no page sends more than one)
VERS_PER_KEY = 4    # basis (production design): a page holds the version of its last answer; a second tab or device may be one or two answers behind
VERS_MAX = 32       # basis (production design): a page holds one version per session; an entry is a digest + id per item (<= 1000 items)


def delta_enabled():
    """[web] thread_delta (env WEB_THREAD_DELTA, default on)."""
    return os.environ.get("WEB_THREAD_DELTA", "1").strip().lower() not in ("0", "false", "no", "off")


def principal(headers):
    """Auth context of a request: a hash of the bearer token (the raw token is never kept), "-" without one (login off: loopback only)."""
    auth = (headers.get("authorization") or "").strip()
    return hashlib.sha256(auth.encode("utf-8")).hexdigest()[:32] if auth else "-"


def stable_view(obj):
    """The answer without the clock-like fields that differ on every call (`now`; the age of the history file, of which only "over 900 s"
    matters to the page). Shallow copies: `obj` is not changed."""
    v = dict(obj)
    v.pop("now", None)
    turn = v.get("turn")
    if isinstance(turn, dict) and "file_age_s" in turn:
        turn = dict(turn)
        age = turn.pop("file_age_s")
        turn["file_age_over_900"] = age is not None and age > 900
        v["turn"] = turn
    return v


def make_etag(who, scope, obj):
    stable = json.dumps(stable_view(obj), ensure_ascii=False, sort_keys=True, default=str)
    h = hashlib.sha256()
    for part in (_SALT, who, scope, stable):
        h.update(part.encode("utf-8"))
        h.update(b"\0")
    return '"%s"' % h.hexdigest()[:32]


def held_validators(headers):
    """If-None-Match as a list of strong validators (a proxy may have made them weak: W/"..")."""
    out = []
    for t in (headers.get("if-none-match") or "").split(",")[:_MAX_VALIDATORS]:
        t = t.strip()
        if t.startswith("W/"):
            t = t[2:]
        if t:
            out.append(t)
    return out


def _canon(items):
    """One sha256 digest of the canonical JSON per item: delta_plan only compares items for equality, so a kept version costs 32 bytes per
    item plus its id instead of a copy of the whole text (a 1000-item window of 3 KB items: about 0.1 MB instead of 3 MB)."""
    return [hashlib.sha256(json.dumps(i, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).digest() for i in items]


def _ids(items):
    return [(i.get("id") if isinstance(i, dict) else None) for i in items]


def delta_plan(old_c, old_ids, new_c, new_ids):
    """(drop, keep) so that new == old[drop:drop+keep] + new[keep:], or None when a full answer is needed (see the module docstring)."""
    if not old_c or not new_c:
        return None
    try:
        drop = old_c.index(new_c[0])
    except ValueError:
        return None
    keep = 0
    while drop + keep < len(old_c) and keep < len(new_c) and old_c[drop + keep] == new_c[keep]:
        keep += 1
    if keep == 0:
        return None
    rest = old_ids[drop + keep:]
    if rest:
        later = set(i for i in new_ids[keep:] if i is not None)
        if any(i is None or i not in later for i in rest):
            return None                    # an item the page holds is gone (rewind / rollback / fork): the page reloads everything
    return drop, keep


class Versions:
    """Item lists of recent thread answers, keyed by (auth context, scope, etag). Bounded per scope and in total."""

    def __init__(self, per_key=VERS_PER_KEY, max_total=VERS_MAX):
        self.per_key, self.max_total = per_key, max_total
        self.d = {}
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            return self.d.get(key)

    def put(self, key, value):
        with self.lock:
            self.d.pop(key, None)
            self.d[key] = value
            same = [k for k in self.d if k[:2] == key[:2]]
            for k in same[:-self.per_key]:          # a working session makes a version per change: keep only its newest few
                self.d.pop(k, None)
            while len(self.d) > self.max_total:
                self.d.pop(next(iter(self.d)))

    def clear(self):
        with self.lock:
            self.d.clear()

    def __len__(self):
        return len(self.d)


THREADS = Versions()


def answer(headers, scope, obj, want_delta=False, versions=None):
    """-> (status, body_obj_or_None, etag). status 304 = the held validator is current (no body). With `versions` the item list of this
    answer is kept and a delta is built when asked for and possible."""
    who = principal(headers)
    etag = make_etag(who, scope, obj)
    held = held_validators(headers)
    if etag in held:
        return 304, None, etag
    if versions is None:
        return 200, obj, etag
    out = dict(obj, etag=etag)
    if not delta_enabled():
        return 200, out, etag
    items = obj.get("items") or []
    new_c, new_ids = _canon(items), _ids(items)
    if want_delta:
        for tag in held:
            got = versions.get((who, scope, tag))
            plan = got and delta_plan(got[0], got[1], new_c, new_ids)
            if plan:
                drop, keep = plan
                out["items"] = items[keep:]
                out["delta"] = {"base": tag, "drop": drop, "keep": keep, "total": len(items)}
                break
    versions.put((who, scope, etag), (new_c, new_ids))
    return 200, out, etag


def response(request, scope, obj, want_delta=False, versions=None):
    """answer() as an HTTP response. `request` None (a direct call from Python) gives the plain object back."""
    if request is None:
        return obj
    status, body, etag = answer(request.headers, scope, obj, want_delta, versions)
    headers = {"ETag": etag, "Cache-Control": CACHE_CONTROL, "Vary": "Authorization"}
    if status == 304:
        return Response(status_code=304, headers=headers)
    return Response(content=json.dumps(body, ensure_ascii=False, default=str).encode("utf-8"), media_type="application/json", headers=headers)
