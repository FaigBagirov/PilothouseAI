"""Bridge restarts over a seeded fake profile: with the persistent read cache the session list, fork relations and record readers must
give EXACTLY the answers of the bridge with the cache switched off, and a warm restart must read nothing from unchanged transcripts.

Methods (named per step):
  * differential testing: oracle = the same bridge_service with BRIDGE_READ_CACHE=0 (whole-file / in-memory readers), run in its own
    process over the same files; compared: all_sessions() rows, fork_relations() (hidden / fork_of / forks), superseded_map(),
    _ua_records() and forkdetect.records() of every transcript;
  * stateful / metamorphic testing across restarts (each step = a new process on the SAME cache database): cold fill -> warm restart ->
    files appended (+ a half-written last line), one truncated, one replaced by another file of the same size and mtime (new inode),
    one deleted, one new -> a corrupt database file -> a database of an older schema version;
  * contract check of the cache: a warm restart over unchanged files reads 0 bytes of transcripts (counter cache_fill).
Pass/fail = exact equality and the 0-byte contract (readcache.py docstring); timings are printed, not judged.
The profile is synthetic (made-up ids, titles and text, see seed()); nothing real is read.
Run: python bridge/test_readcache_restart.py <empty temp dir>
"""
import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------- synthetic profile
def _uid(rnd):
    return str(uuid.UUID(int=rnd.getrandbits(128), version=4))


def _line(kind, u, parent, ts, text, cwd, model="model-a", sidechain=False, usage=None):
    msg = {"role": kind, "content": [{"type": "text", "text": text}] if kind == "assistant" else text}
    if kind == "assistant":
        msg["model"] = model
        if usage:
            msg["usage"] = {"input_tokens": usage, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return json.dumps({"parentUuid": parent, "isSidechain": sidechain, "cwd": cwd, "type": kind, "message": msg, "uuid": u,
                       "timestamp": ts}, separators=(",", ":"))


def _ts(base, k):
    t = base + k * 7
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"


WORDS = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda omicron sigma tau upsilon phi chi psi omega "
         "build test fix check write read parse merge list table value index cache file line block").split()


def _text(rnd, n):
    return " ".join(rnd.choice(WORDS) for _ in range(max(1, n // 6)))


def seed(root, sessions=200, mb=200, folders=8, app_share=0.3, seed_no=7):
    """Write a fake home under root: home/.claude/projects/<folder>/<uuid>.jsonl and app/claude-code-sessions/<a>/<b>/local_<id>.json.
    About 1/5 of the sessions are terminal forks / copies / continuations of an earlier session of the same folder (shared head).
    Returns {"files": n, "bytes": total, "home": path, "app": path}."""
    rnd = random.Random(seed_no)
    home, app = Path(root) / "home", Path(root) / "app"
    proj = home / ".claude" / "projects"
    sess_dir = app / "claude-code-sessions" / "acct0" / "org0"
    for d in (proj, sess_dir):
        d.mkdir(parents=True, exist_ok=True)
    per = int(mb * 1024 * 1024 / sessions)
    made, total = [], 0
    base = 1893456000                                    # a fixed made-up epoch for timestamps
    for i in range(sessions):
        fi = i % folders
        cwd = "X:/work/project%02d" % fi
        fold = proj / ("X--work-project%02d" % fi)
        fold.mkdir(exist_ok=True)
        cid = _uid(rnd)
        lines, parent = [], None
        t0 = base + i * 3600
        same_folder = [m for m in made if m["fi"] == fi]
        kind = rnd.random()
        if same_folder and kind < 0.2:                   # copy the head of an earlier session (fork / copy / continuation)
            src = rnd.choice(same_folder)
            take = rnd.randint(14, min(40, len(src["lines"])))
            lines = list(src["lines"][:take])
            parent = json.loads(lines[-1])["uuid"]
            t0 = src["t0"] + take * 7 + 60
        else:
            first = "Session %d: %s" % (i, _text(rnd, 60))
            u = _uid(rnd)
            lines.append(_line("user", u, None, _ts(t0, 0), first, cwd))
            parent = u
        size = sum(len(x) + 1 for x in lines)
        target = int(per * rnd.uniform(0.3, 1.7))
        k = len(lines)
        own = 0
        while size < target or own < (0 if kind < 0.1 else 6):
            kind_ = "assistant" if k % 2 else "user"
            u = _uid(rnd)
            pad = rnd.choice((80, 300, 1200, 6000, 20000))
            ln = _line(kind_, u, parent, _ts(t0, k), _text(rnd, pad), cwd, usage=(1000 + k) if kind_ == "assistant" else None,
                       sidechain=(rnd.random() < 0.03))
            lines.append(ln)
            parent = u
            size += len(ln) + 1
            k += 1
            own += 1
            if own > 5000:
                break
        if rnd.random() < 0.3:
            lines.append(json.dumps({"type": "ai-title", "aiTitle": "Title %d %s" % (i, _text(rnd, 20)), "sessionId": cid}))
        p = fold / (cid + ".jsonl")
        data = ("\n".join(lines) + "\n").encode("utf-8")
        p.write_bytes(data)
        os.utime(p, (t0 + k * 7, t0 + k * 7))
        total += len(data)
        made.append({"fi": fi, "lines": lines, "t0": t0, "cid": cid})
        if rnd.random() < app_share:
            lid = "local_" + _uid(rnd)
            (sess_dir / (lid + ".json")).write_text(json.dumps({
                "sessionId": lid, "cliSessionId": cid, "title": "App session %d" % i, "cwd": cwd, "model": "model-a",
                "isArchived": False, "lastActivityAt": (t0 + k * 7) * 1000}), encoding="utf-8")
    return {"files": len(made), "bytes": total, "home": str(home), "app": str(app)}


def fake_env(root, bridge_dir, cache_on, port, extra=None):
    root = Path(root)
    home, app = root / "home", root / "app"
    e = {k: v for k, v in os.environ.items() if not k.startswith(("BRIDGE_", "CLAUDE_", "IFACE_", "CONSOLE_"))}
    e.update(TEMP=str(root / "tmp"), TMP=str(root / "tmp"), BRIDGE_DIR=str(bridge_dir), BRIDGE_USER_HOME=str(home), CLAUDE_APP_DATA=str(app),
             BRIDGE_CLAUDE_DIR=str(home / ".claude"), CLAUDE_ACC_ROOT=str(home / ".claude-acc"), BRIDGE_TRASH_DIR=str(root / "trash"),
             CLAUDE_EXE=str(home / "no-claude.exe"), IFACE_META_FILE=str(root / "claude_meta.json"), BRIDGE_PORT=str(port),
             BRIDGE_HOST="127.0.0.1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0", BRIDGE_READ_CACHE="1" if cache_on else "0",
             USERPROFILE=str(home), LOCALAPPDATA=str(home / "AppData" / "Local"), APPDATA=str(home / "AppData" / "Roaming"),
             PYTHONIOENCODING="utf-8")
    (root / "tmp").mkdir(parents=True, exist_ok=True)
    e.update(extra or {})
    return e


# ---------------------------------------------------------------- worker: one "bridge start" in its own process
def worker(out_path):
    sys.path.insert(0, str(HERE))
    t0 = time.time()
    import bridge_service as B
    import forkdetect
    t_import = time.time() - t0
    sess = B.all_sessions()
    rel = B.fork_relations(sess, wait=True)
    sup = B.superseded_map(sess)
    digest = {}
    for s in sess.values():
        p = B.history_path(s.get("cli_id"))
        if p:
            ua = B._ua_records(p)
            rc = forkdetect.records(p)
            digest[s["local_id"]] = hashlib.sha1(json.dumps([sorted(ua.items()), rc], sort_keys=True).encode()).hexdigest()
    rows = {k: {f: v.get(f) for f in ("title", "cwd", "model", "cli_id", "source", "last_activity")} for k, v in sess.items()}
    out = {"rows": rows, "rel": {k: rel[k] for k in ("hidden", "fork_of", "forks")}, "sup": sup, "digest": digest,
           "stats": B.read_stats(), "cache": B.RC.stats() if B.RC is not None else None, "t_total": time.time() - t0, "t_import": t_import}
    Path(out_path).write_text(json.dumps(out, sort_keys=True, default=str), encoding="utf-8")
    if B.RC is not None:
        B.RC.close()


def run_worker(root, bridge_dir, cache_on, tag):
    out = Path(root) / ("out_%s.json" % tag)
    env = fake_env(root, bridge_dir, cache_on, 18797)
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", str(out)], cwd=str(HERE), env=env,
                       capture_output=True, text=True, timeout=900)
    if p.returncode != 0:
        print(p.stdout[-2000:], p.stderr[-3000:])
        raise SystemExit("worker %s failed" % tag)
    return json.loads(out.read_text(encoding="utf-8"))


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: test_readcache_restart.py <empty temp dir>")
    root = Path(sys.argv[1])
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    fails, passed = [], [0]

    def check(cond, what):
        print(("ok:   " if cond else "FAIL: ") + what)
        if cond:
            passed[0] += 1
        else:
            fails.append(what)

    info = seed(root, sessions=60, mb=24)
    print("seeded %d sessions, %.1f MB" % (info["files"], info["bytes"] / 1e6))
    newbr, offbr = root / "bridge_cache", root / "bridge_off"

    def compare(step):
        off = run_worker(root, offbr, False, step + "_off")
        new = run_worker(root, newbr, True, step + "_new")
        for k in ("rows", "rel", "sup", "digest"):
            check(new[k] == off[k], "[%s] %s equal to the cache-off bridge (%d entries)" % (step, k, len(off[k])))
        print("   [%s] time: cache off %.2f s, cache %.2f s; cache_fill %d bytes" % (step, off["t_total"], new["t_total"], new["stats"].get("cache_fill", 0)))
        return off, new

    off, new = compare("cold")
    check(len(off["rel"]["hidden"]) + len(off["rel"]["fork_of"]) > 0, "[cold] the seeded profile has fork relations (%d hidden, %d forks)" % (len(off["rel"]["hidden"]), len(off["rel"]["fork_of"])))
    check(new["cache"] and new["cache"]["files"] > 0, "[cold] the cache database was filled (%s)" % new["cache"])
    off, new = compare("warm")
    check(new["stats"].get("cache_fill", 0) == 0, "[warm] restart over unchanged files read 0 transcript bytes (cache_fill %d)" % new["stats"].get("cache_fill", 0))
    direct = {k: v for k, v in new["stats"].items() if not k.startswith("cache_") and v}
    check(not direct, "[warm] no reader went to the files directly (list rows and heads served from the cache): %s" % direct)
    check(off["stats"].get("ua_records", 0) > 0, "[warm] negative control: the cache-off bridge did read the transcripts (%d bytes)" % off["stats"].get("ua_records", 0))
    # mutations
    files = sorted((root / "home" / ".claude" / "projects").glob("*/*.jsonl"))
    rnd = random.Random(3)
    a, b, c, d = files[3], files[10], files[17], files[24]
    with open(a, "ab") as f:
        last = json.loads(a.read_bytes().splitlines()[-1]) if a.stat().st_size else {}
        f.write((_line("user", _uid(rnd), last.get("uuid"), _ts(1893456000, 99999), "appended prompt", last.get("cwd") or "X:/w") + "\n").encode())
        f.write(_line("assistant", _uid(rnd), None, _ts(1893456000, 100000), "half", "X:/w")[:40].encode())
    raw = b.read_bytes()
    b.write_bytes(raw[:raw.rfind(b"\n", 0, len(raw) // 2) + 1])
    st = os.stat(c)
    rawc = c.read_bytes()
    lines = rawc.split(b"\n")
    lines[2], lines[3] = lines[3], lines[2]                   # same bytes, other order: same size
    tmpf = c.with_suffix(".tmp")
    tmpf.write_bytes(b"\n".join(lines))
    os.utime(tmpf, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmpf, c)
    os.remove(d)
    seed(root / "extra", sessions=2, mb=1, seed_no=99)
    for q in (root / "extra" / "home" / ".claude" / "projects").glob("*/*.jsonl"):
        dst = root / "home" / ".claude" / "projects" / q.parent.name / q.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(q, dst)
    compare("mutated")
    # corrupt database file
    db = newbr / "state" / "read_cache.sqlite"
    for suf in ("-wal", "-shm"):
        try:
            os.remove(str(db) + suf)
        except OSError:
            pass
    with open(db, "r+b") as f:
        f.seek(100)
        f.write(os.urandom(8000))
    compare("corrupt db")
    # older schema version
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(str(db) + suf)
        except OSError:
            pass
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE files(fid INTEGER PRIMARY KEY, path TEXT, size INTEGER)")
    con.execute("PRAGMA user_version=2")
    con.commit()
    con.close()
    off, new = compare("old schema")
    check(new["cache"] and new["cache"]["rebuilds"] == 1, "[old schema] database rebuilt once (%s)" % new["cache"])
    print("\npassed %d, failed %d" % (passed[0], len(fails)))
    print("FAILED: %d" % len(fails) if fails else "ALL OK")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        main()
