"""Tests for the chunked attachment upload in claude_bridge.py (up to 1 GB, 8 MB parts, written straight to disk).

Method: boundary-value analysis (size 0, 1, 1 GB, 1 GB + 1; chunk = remaining size, size + 1) and equivalence classes (valid / wrong offset /
unknown id / incomplete finish / resource limits), plus a stand-in clock and disk (monkeypatch) for the stale-upload and low-disk cases;
security: a file name with path parts is reduced to a safe name and the file stays inside the upload folder.
Run: python web/test_chunk_upload.py <scratch dir>      (needs fastapi, httpx and python-multipart)
"""
import os
import sys
import tempfile

TESTDIR = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(tempfile.gettempdir(), "chunkupload_test")
os.makedirs(TESTDIR, exist_ok=True)
os.environ["CLAUDE_BRIDGE_UPLOADS"] = TESTDIR
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import shutil
import time
from collections import namedtuple

from fastapi import FastAPI
from fastapi.testclient import TestClient

import claude_bridge as cb

app = FastAPI()
app.include_router(cb.router)
C = TestClient(app)
GB = 1024 * 1024 * 1024
MB = 1024 * 1024


def reset():
    for uid in list(cb._uploads):
        cb._upload_drop(uid)
    cb._uploads.clear()


def start(size, name="a b.bin"):
    return C.post("/api/claude/bridge/upload/start", json={"name": name, "size": size})


def put(uid, off, data):
    return C.put("/api/claude/bridge/upload/%s?offset=%d" % (uid, off), content=data)


def test_three_chunks_identical():
    reset()
    data = os.urandom(5 * MB + 123)
    r = start(len(data), "../evil name.bin"); assert r.status_code == 200, r.text
    j = r.json(); uid = j["id"]; assert j["chunk"] == 8 * MB
    a, b = 2 * MB, 4 * MB
    assert put(uid, 0, data[:a]).json() == {"received": a}
    assert put(uid, a, data[a:b]).json() == {"received": b}
    assert put(uid, b, data[b:]).json() == {"received": len(data)}
    f = C.post("/api/claude/bridge/upload/%s/finish" % uid); assert f.status_code == 200, f.text
    fj = f.json()
    assert fj["ok"] and fj["size"] == len(data) and fj["name"] == "evil_name.bin"
    assert open(fj["path"], "rb").read() == data
    assert not os.path.exists(fj["path"] + ".part")
    assert os.path.abspath(fj["path"]).startswith(os.path.abspath(TESTDIR))


def test_size_boundaries():
    reset()
    r = start(GB); assert r.status_code == 200, r.text
    reset()
    r = start(GB + 1); assert r.status_code == 413 and "1 GB" in r.json()["detail"]
    assert start(0).status_code == 400
    assert start(-5).status_code == 400
    r = start(1); assert r.status_code == 200
    reset()


def test_wrong_offset_and_resume():
    reset()
    data = os.urandom(3 * MB)
    uid = start(len(data)).json()["id"]
    assert put(uid, 0, data[:MB]).status_code == 200
    r = put(uid, 2 * MB, data[2 * MB:])
    assert r.status_code == 409 and r.json()["received"] == MB
    r = put(uid, 0, data[:MB])      # repeat of an already received part is also a wrong offset
    assert r.status_code == 409 and r.json()["received"] == MB
    assert put(uid, MB, data[MB:]).json()["received"] == 3 * MB
    f = C.post("/api/claude/bridge/upload/%s/finish" % uid).json()
    assert open(f["path"], "rb").read() == data


def test_chunk_past_size_and_too_big():
    reset()
    uid = start(1000).json()["id"]
    r = put(uid, 0, b"x" * 1001); assert r.status_code == 400
    r = put(uid, 0, b"x" * 1000); assert r.status_code == 200      # the rejected part left nothing behind
    reset()
    uid = start(40 * MB).json()["id"]
    r = put(uid, 0, b"x" * (16 * MB + 1)); assert r.status_code == 400
    assert put(uid, 0, b"x" * (16 * MB)).status_code == 200        # exactly 16 MB is allowed
    reset()


def test_finish_incomplete_and_unknown():
    reset()
    uid = start(100).json()["id"]
    put(uid, 0, b"x" * 50)
    r = C.post("/api/claude/bridge/upload/%s/finish" % uid)
    assert r.status_code == 409 and r.json()["received"] == 50
    assert C.post("/api/claude/bridge/upload/nope/finish").status_code == 404
    assert put("nope", 0, b"x").status_code == 404
    reset()


def test_low_disk():
    reset()
    D = namedtuple("usage", "total used free")
    orig = shutil.disk_usage
    try:
        shutil.disk_usage = lambda p: D(100 * GB, 0, 5 * GB + 100)
        assert start(100).status_code == 200            # exactly 5 GB stays free: allowed
        shutil.disk_usage = lambda p: D(100 * GB, 0, 5 * GB + 100)
        r = start(101); assert r.status_code == 507 and "disk" in r.json()["detail"]
    finally:
        shutil.disk_usage = orig
    reset()


def test_parallel_limit():
    """No cap on parallel uploads (a message with 19 attachments): 25 at once all start and all finish byte-identical."""
    reset()
    ids = [start(10).json()["id"] for _ in range(25)]
    assert len(set(ids)) == 25
    for i in ids:
        assert put(i, 0, b"y" * 10).status_code == 200
        assert C.post("/api/claude/bridge/upload/%s/finish" % i).status_code == 200
    reset()


def test_open_uploads_capped():
    """Review L1: at most UPLOAD_MAX_OPEN (64) uploads in progress; the 65th is refused with 429 and a clear text, a finished one frees a place."""
    reset()
    ids = [start(10).json()["id"] for _ in range(cb.UPLOAD_MAX_OPEN)]
    r = start(10)
    assert r.status_code == 429 and "too many uploads" in r.json()["detail"], r.text
    assert put(ids[0], 0, b"y" * 10).status_code == 200 and C.post("/api/claude/bridge/upload/%s/finish" % ids[0]).status_code == 200
    assert start(10).status_code == 200
    reset()


def test_finished_file_named_part_is_not_swept():
    """Review L2: a finished attachment whose NAME ends in .part must survive the sweep; a real partial file of a forgotten upload is removed."""
    reset()
    r = C.post("/api/claude/bridge/upload", files={"file": ("backup.part", b"keep me")})
    old = r.json()["path"]
    uid = start(7, "second.part").json()["id"]
    assert put(uid, 0, b"1234567").status_code == 200
    new = C.post("/api/claude/bridge/upload/%s/finish" % uid).json()["path"]
    assert old.endswith("backup.part") and new.endswith("second.part") and not cb._uploads
    forgotten = os.path.join(os.path.dirname(new), "deadbeef_x.bin" + cb.PART_SUFFIX)       # a partial file of an upload the server forgot
    open(forgotten, "wb").write(b"zz")
    past = time.time() - 31 * 60
    for p in (old, new, forgotten):
        os.utime(p, (past, past))
    cb._upload_sweep()
    assert os.path.exists(old) and os.path.exists(new), "finished files named *.part were deleted"
    assert not os.path.exists(forgotten)
    reset()


def test_periodic_sweep_without_new_upload():
    """Review L1: an abandoned upload and its partial file are removed by the timer, with no further start call."""
    import asyncio
    reset()
    uid = start(10).json()["id"]
    part = cb._uploads[uid]["part"]
    cb._uploads[uid]["t"] = time.time() - cb.UPLOAD_IDLE - 5
    old_every, cb.UPLOAD_SWEEP_EVERY = cb.UPLOAD_SWEEP_EVERY, 0.05

    async def run():
        cb._upload_sweeper_start()
        await asyncio.sleep(0.4)
        cb._sweeper["task"].cancel()
    try:
        asyncio.run(run())
    finally:
        cb.UPLOAD_SWEEP_EVERY = old_every
        cb._sweeper["task"] = None
    assert uid not in cb._uploads and not os.path.exists(part)
    reset()


def test_stale_dropped():
    reset()
    uid = start(100).json()["id"]
    part = cb._uploads[uid]["part"]
    assert os.path.exists(part)
    real = time.time
    try:
        time.time = lambda: real() + 30 * 60 + 5
        assert start(10).status_code == 200            # the sweep runs on start
    finally:
        time.time = real
    assert uid not in cb._uploads and not os.path.exists(part)
    assert put(uid, 0, b"x").status_code == 404
    reset()


def test_finish_refused_while_part_is_written():
    # Review remark: finish must not rename the file while a part is being written (method: race-window boundary, busy flag forced on)
    import asyncio
    reset()
    uid = start(10).json()["id"]
    assert put(uid, 0, b"x" * 10).status_code == 200
    cb._uploads[uid]["busy"] = True
    f = C.post("/api/claude/bridge/upload/%s/finish" % uid)
    assert f.status_code == 409 and uid in cb._uploads and os.path.exists(cb._uploads[uid]["part"])
    cb._uploads[uid]["busy"] = False
    assert C.post("/api/claude/bridge/upload/%s/finish" % uid).status_code == 200
    # check and set of the busy flag must run on the event-loop thread without a hop: the three routes are coroutines
    for fn in (cb.api_bridge_upload_start, cb.api_bridge_upload_chunk, cb.api_bridge_upload_finish):
        assert asyncio.iscoroutinefunction(fn), fn.__name__
    reset()


def test_old_multipart_route():
    reset()
    r = C.post("/api/claude/bridge/upload", files={"file": ("small.txt", b"hello")})
    assert r.status_code == 200 and open(r.json()["path"], "rb").read() == b"hello"
    r = C.post("/api/claude/bridge/upload", files={"file": ("big.bin", b"x" * (26 * MB))})
    assert r.status_code == 413


if __name__ == "__main__":
    n = 0
    for k, v in sorted(globals().items()):
        if k.startswith("test_") and callable(v):
            v(); n += 1; print("PASS", k)
    reset()
    print("ALL PASSED: %d tests" % n)
