"""Thread delta of the Claude page (web/saver.py + mergeThreadDelta in claude_live.html): /thread?delta=1 sends only the items from the first
difference on, and never loses or duplicates a message.

Method: equivalence classes of the held validator (none / valid and older / unknown / weak / current / of another session / of another
login / of an earlier server process) x the kind of change of the item list (append / edited in place / truncated by a rewind / truncated
and continued / window slide / head replaced by a fork or rotated transcript / nothing / only non-item fields), each with its expected
answer (delta, full, 304). Negative controls: a truncated transcript gives a full answer (the page reloads everything); a foreign or stale
validator gives a full 200; a validator of session A never gives 304 or a delta for session B; [web] thread_delta = false never sends a delta.
Oracle (property-based test with a fixed seed): over a random sequence of appends, bursts, in-place edits, rewinds, rewinds + new
messages, forks and idle polls, the thread rebuilt from the answers must equal the full answer of the same state exactly, with no
duplicate and no missing item id, at every step. The page's own JavaScript merge function (extracted from claude_live.html and run in node)
must rebuild the same lists as the Python reference for every delta of that sequence.
Basis: the contract in the web/saver.py docstring; the bounds VERS_PER_KEY / VERS_MAX are read from the module, not chosen here. The
sequence length (400 steps) only needs to hit every operation many times; the run prints how often each one occurred.

Usage:  python web/test_thread_delta.py <empty temp dir>        (needs requirements.txt; node on PATH for the page-side check)
"""
import copy, json, os, random, shutil, subprocess, sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_thread_delta").resolve()
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
os.environ.pop("WEB_THREAD_DELTA", None)
sys.path.insert(0, str(HERE))
import saver as SV  # noqa: E402

fails, passed = [], 0


def check(cond, what, extra=""):
    global passed
    if cond:
        passed += 1; print("ok   ", what)
    else:
        fails.append(what); print("FAIL ", what, ("  " + str(extra)[:400]) if extra != "" else "")


TOK_A, TOK_B = "Bearer token-of-login-a", "Bearer token-of-login-b"


def hdr(inm=None, auth=TOK_A):
    h = {}
    if inm:
        h["if-none-match"] = inm
    if auth:
        h["authorization"] = auth
    return h


def mk(n, start=0, sid="s1"):
    return {"now": 1000.0 + n, "session": {"title": "t", "local_id": sid}, "turn": {"idle": False, "file_age_s": 3, "total": n, "returned": n},
            "items": [{"id": "i%d" % k, "role": "assistant", "text": "text %d" % k} for k in range(start, start + n)], "pending": []}


V = SV.Versions()


def ask(obj, inm=None, delta=True, scope="thread|s1|100", auth=TOK_A, versions=None):
    st, body, tag = SV.answer(hdr(inm, auth), scope, copy.deepcopy(obj), delta, versions if versions is not None else V)
    return st, body, tag


def rebuild(held, d):
    """Python reference of the page's mergeThreadDelta (claude_live.html)."""
    dl = d.get("delta")
    if not dl:
        return d
    if held is None or dl["base"] != held.get("etag") or not (dl["drop"] >= 0 and dl["keep"] > 0 and dl["drop"] + dl["keep"] <= len(held["items"])):
        return None
    items = held["items"][dl["drop"]:dl["drop"] + dl["keep"]] + d["items"]
    if len(items) != dl["total"]:
        return None
    out = {k: v for k, v in d.items() if k != "delta"}
    out["items"] = items
    return out


def same(a, b):
    """Equal as the page sees them: the etag field and the clock-like fields (which a 304 does not refresh) are left out."""
    a, b = SV.stable_view(a), SV.stable_view(b)
    for x in (a, b):
        x.pop("etag", None)
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def full_of(obj):
    return SV.answer({}, "oracle", copy.deepcopy(obj), False, None)[1]


# 1. no validator -> full answer with its etag, no delta key
base = mk(5)
st1, b1, tag1 = ask(base)
check(st1 == 200 and "delta" not in b1 and b1["etag"] == tag1 and len(b1["items"]) == 5, "no validator: full body with its etag")

# 2. valid older validator + append -> delta with the tail only
n2 = mk(7)
st2, b2, tag2 = ask(n2, tag1)
check(st2 == 200 and b2.get("delta") == {"base": tag1, "drop": 0, "keep": 5, "total": 7} and [i["id"] for i in b2["items"]] == ["i5", "i6"],
      "append 2 items: delta keep=5, tail of 2", b2.get("delta"))
held2 = rebuild(b1, b2)
check(held2 is not None and same(held2, full_of(n2)), "append: rebuilt thread equals the full answer (oracle)")

# 3. delta not asked for (older page) -> full
st3, b3, _ = ask(n2, tag1, delta=False)
check("delta" not in b3 and len(b3["items"]) == 7, "delta=0: full body")

# 4. current validator -> 304 without body
st4, b4, _ = ask(n2, tag2)
check(st4 == 304 and b4 is None, "validator is current: 304")

# 5. item edited in place (a tool result arrived late, same id) + new item -> delta resends from the edited item
n5 = copy.deepcopy(n2); n5["items"][3]["text"] = "text 3 (result arrived)"; n5["items"].append({"id": "i7", "role": "assistant", "text": "text 7"})
st5, b5, tag5 = ask(n5, tag2)
check(b5.get("delta", {}).get("keep") == 3 and [i["id"] for i in b5["items"]] == ["i3", "i4", "i5", "i6", "i7"],
      "edited item 3 + new item: delta keeps 3 and resends from the edited one", b5.get("delta"))
check(same(rebuild(held2, b5), full_of(n5)), "edit in place: rebuilt equals full (oracle)")

# 6. NEGATIVE CONTROL: rewind truncates the transcript -> full answer, never a delta
n6 = copy.deepcopy(n5); n6["items"] = n6["items"][:4]
st6, b6, tag6 = ask(n6, tag5)
check(st6 == 200 and "delta" not in b6 and [i["id"] for i in b6["items"]] == ["i0", "i1", "i2", "i3"], "rewind (tail cut): full answer, the page reloads")
n6b = copy.deepcopy(n5); n6b["items"] = n6b["items"][:4] + [{"id": "z1", "role": "owner", "text": "after rewind"}]
st6b, b6b, _ = ask(n6b, tag5)
check("delta" not in b6b and len(b6b["items"]) == 5, "rewind + a new message: full answer (held items i4..i7 are gone)")
n6c = copy.deepcopy(n5); del n6c["items"][2]
check("delta" not in ask(n6c, tag5)[1], "one item removed from the middle: full answer")

# 7. sliding window (limit reached: head drops, tail grows) -> delta with drop
w0 = mk(10)
_, bw0, tw0 = ask(w0, None, scope="thread|w|10")
w1 = mk(10, start=2)
_, bw1, _ = ask(w1, tw0, scope="thread|w|10")
check(bw1.get("delta") == {"base": tw0, "drop": 2, "keep": 8, "total": 10} and len(bw1["items"]) == 2, "window slide: drop 2, keep 8, tail 2", bw1.get("delta"))
check(same(rebuild(bw0, bw1), full_of(w1)), "window slide: rebuilt equals full (oracle)")

# 8. unknown / stale / foreign validators -> full 200
st8, b8, _ = ask(n2, '"deadbeef"')
check(st8 == 200 and "delta" not in b8 and len(b8["items"]) == 7, "unknown validator: full body")
st8b, b8b, _ = ask(n2, tag1, scope="thread|s2|100")
check(st8b == 200 and "delta" not in b8b, "validator of session s1 sent for session s2: full body, no delta")
same_content = mk(3)
_, _, ta = ask(same_content, None, scope="thread|A|100")
stx, bx, tb = ask(same_content, ta, scope="thread|B|100")
check(stx == 200 and ta != tb, "identical content in sessions A and B: different validators, A's never gives 304 for B")
st8c, b8c, _ = ask(n2, tag1, auth=TOK_B)
check(st8c == 200 and "delta" not in b8c, "validator of login A sent with login B: full body, no delta")
_, _, tag_now = ask(n2)
st8d, _, _ = ask(n2, tag_now, auth=TOK_B)
check(st8d == 200, "current validator of login A sent with login B: 200, not 304")
old_salt = SV._SALT
_, _, t_before = ask(n2)
SV._SALT = "another-process"                               # a new process: other salt and no kept versions
st8e, b8e, _ = ask(n2, t_before, versions=SV.Versions())
SV._SALT = old_salt
check(st8e == 200 and "delta" not in b8e, "validator of an earlier server process (other salt): full 200")

# 9. head replaced (fork / rotated transcript) -> full
n9 = mk(6, start=50)
st9, b9, _ = ask(n9, tag2)
check("delta" not in b9 and len(b9["items"]) == 6, "no common item (fork / rotation): full body")

# 10. weak validator from a proxy is accepted
_, b10, _ = ask(n5, "W/" + tag2)
check("delta" in b10 and b10["delta"]["base"] == tag2, "weak validator W/.. works as the delta base")

# 11. only non-item fields changed (a pending message) -> empty tail, the rest arrives
n11 = copy.deepcopy(n5); n11["pending"] = [{"id": "m1", "status": "waiting"}]
_, b11, _ = ask(n11, tag5)
check(b11.get("delta", {}).get("keep") == 8 and b11["items"] == [] and b11["pending"] == [{"id": "m1", "status": "waiting"}],
      "pending message only: empty item tail, pending in the answer", b11.get("delta"))

# 12. empty list -> full
n12 = mk(0)
check("delta" not in ask(n12, tag2)[1], "empty list: full body")

# 13. clock-like fields do not change the validator
n13 = copy.deepcopy(n2); n13["now"] = 99999.0; n13["turn"]["file_age_s"] = 40
check(ask(n13, tag2)[0] == 304, "later clock and older file (under 900 s): still 304")

# 14. [web] thread_delta = false -> never a delta
os.environ["WEB_THREAD_DELTA"] = "0"
Voff = SV.Versions()
_, _, t0 = ask(mk(3), None, versions=Voff)
st14, b14, _ = ask(mk(4), t0, versions=Voff)
check(st14 == 200 and "delta" not in b14 and len(Voff) == 0, "thread_delta off: full body and no versions kept")
os.environ.pop("WEB_THREAD_DELTA")

# 15. memory bounds (values from the module)
Vm = SV.Versions()
for i in range(SV.VERS_MAX + 10):
    ask(mk(3, start=i), None, scope="thread|mem%d|100" % i, versions=Vm)
check(len(Vm) <= SV.VERS_MAX, "kept versions are bounded (%d <= %d)" % (len(Vm), SV.VERS_MAX))
Vq = SV.Versions()
ask(mk(4), None, scope="thread|quiet|100", versions=Vq)
for i in range(40):
    ask(mk(5 + i), None, scope="thread|busy|100", versions=Vq)
check(any(k[1] == "thread|quiet|100" for k in Vq.d), "a busy session does not evict a quiet session's version")
check(len([k for k in Vq.d if k[1] == "thread|busy|100"]) <= SV.VERS_PER_KEY, "versions per session are bounded (<= %d)" % SV.VERS_PER_KEY)

# 15b. memory bound in bytes (review finding: 32 kept versions of a 1000-item x 3 KB thread raised the server's memory by 133 MB when every
# version held a copy of the item texts). Conditions: 34 scopes (2 over VERS_MAX) of a 1000-item window, ~3 KB of text per item, measured
# with tracemalloc after the answers are dropped. Basis: the kept store must be smaller than one copy of the texts it describes
# (32 x 1000 x 3 KB = the old design's lower bound); the measured size is printed.
import gc, tracemalloc  # noqa: E402
big = mk(1000)
for k, it in enumerate(big["items"]):
    it["text"] = ("word%d " % k) * 430
text_bytes = sum(len(i["text"]) for i in big["items"])
gc.collect(); tracemalloc.start(); before = tracemalloc.get_traced_memory()[0]
Vb = SV.Versions()
for i in range(SV.VERS_MAX + 2):
    SV.answer({"authorization": TOK_A}, "thread|big%d|1000" % i, big, True, Vb)
gc.collect(); kept = tracemalloc.get_traced_memory()[0] - before; tracemalloc.stop()
check(len(Vb) == SV.VERS_MAX and kept < SV.VERS_MAX * text_bytes,
      "version store of %d 1000-item windows: %.1f MB kept (a copy of the texts would be %.1f MB)" % (len(Vb), kept / 1e6, SV.VERS_MAX * text_bytes / 1e6))
del big, Vb

# 16. direct Python call (request None) gives the object itself
check(SV.response(None, "thread|s1|100", base, True, V) is base, "response(None, ...) returns the object itself")

# 17. property test: random sequence, oracle = full answer of the same state
rnd = random.Random(424242)
LIMIT = 12
cur = [{"id": "r%d" % k, "role": "assistant", "text": "t%d" % k} for k in range(6)]
nid = 100
held, tag = None, None
ops, kinds, bad, js_cases = Counter(), Counter(), None, []
Vr = SV.Versions()
for step in range(400):
    op = rnd.choice(["append", "append", "burst", "edit", "rewind", "rewind_new", "fork", "none"])
    ops[op] += 1
    if op == "append":
        cur = cur + [{"id": "r%d" % nid, "role": "tool", "text": "x%d" % nid}]; nid += 1
    elif op == "burst":
        for _ in range(rnd.randint(2, 5)):
            cur = cur + [{"id": "r%d" % nid, "role": "tool", "text": "x%d" % nid}]; nid += 1
    elif op == "edit" and cur:
        j = rnd.randrange(max(0, len(cur) - LIMIT), len(cur)); cur = [dict(c) for c in cur]; cur[j]["text"] += "+"
    elif op in ("rewind", "rewind_new") and len(cur) > 3:
        cur = cur[:rnd.randint(1, len(cur) - 1)]
        if op == "rewind_new":
            cur = cur + [{"id": "r%d" % nid, "role": "owner", "text": "after rewind %d" % nid}]; nid += 1
    elif op == "fork":
        cur = [{"id": "f%d_%d" % (step, k), "role": c["role"], "text": c["text"]} for k, c in enumerate(cur)]
    obj = mk(0); obj["items"] = cur[-LIMIT:]; obj["now"] = 5000.0 + step
    want = full_of(obj)
    st, b, t = ask(obj, tag, scope="thread|rnd|%d" % LIMIT, versions=Vr)
    if st == 304:
        kinds["304"] += 1
        got = held
    else:
        kinds["delta" if "delta" in b else "full"] += 1
        if "delta" in b:
            js_cases.append({"prev": {"d": held, "tag": tag}, "d": b})
        got = rebuild(held, b)
        if got is None:                                   # the page would reload: that is allowed, but the server must not cause it here
            bad = (step, op, "delta did not fit the held thread"); break
    ids = [i["id"] for i in got["items"]]
    if not same(got, want) or len(ids) != len(set(ids)):
        bad = (step, op, "rebuilt != full or duplicate ids"); break
    if st == 200 and "delta" in b:                         # a delta only when every held item after the dropped head still exists
        gone = set(i["id"] for i in held["items"][b["delta"]["drop"]:]) - set(ids)
        if gone:
            bad = (step, op, "a delta was sent although held items disappeared: %s" % sorted(gone)[:5]); break
    if op in ("rewind", "rewind_new", "fork") and st == 200 and "delta" not in b:
        kinds["full_after_" + op] += 1
    held, tag = got, t
check(bad is None, "400 random steps: rebuilt thread equals the full one every time, no duplicate or missing id (%s; answers %s)%s"
      % (dict(ops), dict(kinds), "" if bad is None else " FIRST BAD " + str(bad)))
check(kinds["delta"] > 0 and kinds["full"] > 0 and kinds["304"] > 0, "the random run produced deltas, full answers and 304s (%s)" % dict(kinds))

# 18. the page's own merge function (node) rebuilds the same lists as the Python reference for every delta of the run
page = (HERE / "claude_live.html").read_text(encoding="utf-8")
a = page.find("  function mergeThreadDelta(prev, d) {")
e = page.find("\n  }\n", a)
fn = page[a:e + 4] if a >= 0 and e > a else ""
check(bool(fn), "mergeThreadDelta found in claude_live.html")
if fn and shutil.which("node"):
    want_js = [rebuild(c["prev"]["d"], c["d"]) for c in js_cases]
    # negative controls for the page side: wrong base, keep out of range, wrong total -> null
    if js_cases:
        c0 = js_cases[-1]
        wrong_base = {"prev": c0["prev"], "d": dict(c0["d"], delta=dict(c0["d"]["delta"], base='"other"'))}
        out_range = {"prev": c0["prev"], "d": dict(c0["d"], delta=dict(c0["d"]["delta"], keep=len(c0["prev"]["d"]["items"]) + 1))}
        bad_total = {"prev": c0["prev"], "d": dict(c0["d"], delta=dict(c0["d"]["delta"], total=c0["d"]["delta"]["total"] + 1))}
        js_cases += [wrong_base, out_range, bad_total]
        want_js += [None, None, None]
    (tmp / "cases.json").write_text(json.dumps(js_cases), encoding="utf-8")
    (tmp / "run.js").write_text(fn + "\nconst cs = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));\n"
                                "process.stdout.write(JSON.stringify(cs.map(c => mergeThreadDelta(c.prev, c.d))));\n", encoding="utf-8")
    r = subprocess.run(["node", str(tmp / "run.js"), str(tmp / "cases.json")], capture_output=True, text=True, encoding="utf-8", timeout=120)
    got_js = json.loads(r.stdout) if r.returncode == 0 and r.stdout else None
    check(got_js is not None and len(got_js) == len(want_js), "node ran the page's merge on %d cases" % len(want_js), r.stderr[-300:])
    if got_js is not None:
        mism = [i for i, (g, w) in enumerate(zip(got_js, want_js)) if (g is None) != (w is None) or (g is not None and not same(g, w))]
        check(not mism, "page merge == Python reference for all %d cases (3 negative controls give null)" % len(want_js), mism[:5])
elif fn:
    check(False, "node is on PATH (needed for the page-side check)")

# 19. idle backoff survives the 60th-poll resync (review finding): the page keeps its unchanged-poll count when a full answer carries the
# etag it already holds for the same URL. Equivalence classes of sameAsHeld (page code, run in node) with negative controls.
a2 = page.find("  function sameAsHeld(prev, url, d) {")
e2 = page.find("\n", a2)
fn2 = page[a2:e2] if a2 >= 0 else ""
check(bool(fn2) and "if (!sameAsHeld(lastThread, url, d)) { threadSame = 0; }" in page, "loadThread resets the idle count only through sameAsHeld")
if fn2 and shutil.which("node"):
    P = {"url": "/t?limit=100&delta=1", "tag": '"e1"', "d": {}}
    cases = [(P, P["url"], {"etag": '"e1"', "items": []}, True),                              # resync, nothing changed: keep the count
             (P, P["url"], {"etag": '"e2"', "items": []}, False),                             # changed
             (P, P["url"], {"etag": '"e1"', "items": [], "delta": {"base": '"e1"'}}, False),  # a delta is a change
             (P, "/t?limit=200&delta=1", {"etag": '"e1"', "items": []}, False),                # another URL (window)
             (dict(P, tag=""), P["url"], {"etag": "", "items": []}, False),                    # no etag held
             (None, P["url"], {"etag": '"e1"', "items": []}, False)]
    (tmp / "same.json").write_text(json.dumps([[c[0], c[1], c[2]] for c in cases]), encoding="utf-8")
    (tmp / "same.js").write_text(fn2 + "\nconst cs = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));\n"
                                 "process.stdout.write(JSON.stringify(cs.map(c => sameAsHeld(c[0], c[1], c[2]))));\n", encoding="utf-8")
    r = subprocess.run(["node", str(tmp / "same.js"), str(tmp / "same.json")], capture_output=True, text=True, encoding="utf-8", timeout=60)
    got = json.loads(r.stdout) if r.returncode == 0 and r.stdout else None
    check(got == [c[3] for c in cases], "sameAsHeld: same etag + same URL keeps the idle count; changed / delta / other URL / none reset it", (got, r.stderr[-200:]))

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
