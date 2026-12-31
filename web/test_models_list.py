"""Tests for claude_models.py and the selector list built from it (no network: the fetch function is injected, the real one is never called).
Run: python web/test_models_list.py <scratch dir>
Method: equivalence classes + boundary values (dated ids, 2 vs 3 versions, 2 vs 3 ids on the page), stale/fresh cache controls; the opt-in switch:
off (default) -> aliases only and no fetch started, on + empty [claude] models -> aliases + the cached full ids, an explicit list always wins;
privacy: the request carries no identifying header and the module reads no account or session data."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BASE = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None
if BASE:
    os.makedirs(BASE, exist_ok=True)
os.environ.setdefault("WEB_SIMPLE_DATA_DIR", BASE or tempfile.gettempdir())
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claude_models as cm

SAMPLE = """<table>claude-opus-5-6 claude-opus-5-6 claude-opus-5-5 claude-opus-5-4 claude-opus-4-20250514
claude-sonnet-5-7, claude-sonnet-4-5-20250929 claude-haiku-5-5 claude-fable-5-3 claude-opus-4-1-20250805</table>"""


class T(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=BASE)
        self.p = Path(self.d) / "c.json"
        cm._refreshing = False

    def test_extract_skips_dates_and_dups(self):
        ids = cm.extract_ids(SAMPLE)
        self.assertIn(("opus", 5, 6), ids)
        self.assertIn(("opus", 4, 1), ids)           # claude-opus-4-1-20250805 -> 4.1
        self.assertNotIn(("opus", 4, 20), ids)
        self.assertFalse([i for i in ids if i[2] > 99])
        self.assertEqual(sum(1 for i in ids if i == ("opus", 5, 6)), 1)

    def test_build_two_newest_order_labels(self):
        out = cm.build_list(cm.extract_ids(SAMPLE))
        ids = [m[0] for m in out]
        self.assertEqual(ids, ["claude-fable-5-3", "claude-fable-5-2", "claude-opus-5-6", "claude-opus-5-5",
                               "claude-sonnet-5-7", "claude-sonnet-5-6", "claude-haiku-5-5"])
        self.assertEqual(dict(out)["claude-sonnet-5-7"], "Sonnet 5.7")

    def test_merge_with_static(self):
        out = cm.build_list(set(), static=cm.STATIC)
        self.assertEqual([m[0] for m in out], ["claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-haiku-5-5"])
        self.assertIn("claude-haiku-5-5", [m[0] for m in out])

    def test_fewer_than_3_is_failure_keeps_cache(self):
        self.p.write_text(json.dumps({"models": [["claude-opus-5-6", "Opus 5.6"]], "fetched_at": 1}))
        ok = cm.refresh(lambda: "claude-opus-5-9 claude-opus-5-8", self.p)
        self.assertFalse(ok)
        self.assertEqual(json.loads(self.p.read_text())["fetched_at"], 1)

    def test_fetch_error_never_raises(self):
        def boom():
            raise OSError("down")
        self.assertFalse(cm.refresh(boom, self.p))
        self.assertFalse(self.p.exists())

    def test_refresh_success_writes_cache(self):
        self.assertTrue(cm.refresh(lambda: SAMPLE, self.p, now=100))
        self.assertEqual(json.loads(self.p.read_text())["fetched_at"], 100)

    def test_no_cache_returns_static_and_starts_one_refresh(self):
        jobs = []
        r1 = cm.get_models(fetch=lambda: SAMPLE, path=self.p, start=jobs.append)
        r2 = cm.get_models(fetch=lambda: SAMPLE, path=self.p, start=jobs.append)
        self.assertEqual(r1["source"], "static")
        self.assertEqual(r1["models"], cm.STATIC)
        self.assertEqual(len(jobs), 1)               # second call: a refresh is already running
        jobs[0]()                                    # finish it
        self.assertFalse(cm._refreshing)
        self.assertEqual(cm.get_models(fetch=lambda: SAMPLE, path=self.p, start=jobs.append)["source"], "cache")
        self.assertEqual(len(jobs), 1)               # fresh cache: no new refresh

    def test_stale_cache_returned_at_once(self):
        self.p.write_text(json.dumps({"models": [["claude-opus-5-6", "Opus 5.6"]], "fetched_at": 1000}))
        jobs = []
        r = cm.get_models(path=self.p, now=1000 + cm.CACHE_TTL + 1, start=jobs.append)
        self.assertEqual(r["models"], [["claude-opus-5-6", "Opus 5.6"]])
        self.assertEqual(r["source"], "cache")
        cm.get_models(path=self.p, now=1000 + cm.CACHE_TTL + 2, start=jobs.append)
        self.assertEqual(len(jobs), 1)

    def test_fresh_cache_no_refresh(self):
        self.p.write_text(json.dumps({"models": [["x", "X"]], "fetched_at": 1000}))
        jobs = []
        cm.get_models(path=self.p, now=1000 + cm.CACHE_TTL - 5, start=jobs.append)
        self.assertEqual(jobs, [])

    def test_switch_default_off(self):
        os.environ.pop("CLAUDE_MODELS_FROM_DOCS", None)
        self.assertFalse(cm.enabled())
        for v, want in (("1", True), ("true", True), ("0", False), ("", False), ("no", False)):
            os.environ["CLAUDE_MODELS_FROM_DOCS"] = v
            self.assertEqual(cm.enabled(), want, v)
        os.environ.pop("CLAUDE_MODELS_FROM_DOCS", None)

    def test_no_identifying_data_in_request(self):
        seen = {}

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"x"
        import urllib.request as ur
        orig = ur.urlopen
        ur.urlopen = lambda req, timeout=None: (seen.update(url=req.full_url, headers=dict(req.header_items()), data=req.data), R())[1]
        try:
            cm.default_fetch()
        finally:
            ur.urlopen = orig
        self.assertEqual(seen["url"], cm.DOCS_URL)
        self.assertTrue(seen["url"].startswith("https://"))
        self.assertIsNone(seen["data"])
        self.assertEqual(sorted(k.lower() for k in seen["headers"]), ["accept", "user-agent"])
        self.assertNotIn("Mozilla", seen["headers"]["User-agent"])

    def test_selector(self):
        os.environ["WEB_SIMPLE_DATA_DIR"] = self.d
        os.environ["BRIDGE_DIR"] = self.d
        import claude_bridge as cb
        calls = []
        orig_get = cm.get_models
        cm.get_models = lambda *a, **k: (calls.append(1), {"models": [["claude-opus-5-6", "Opus 5.6"], ["claude-bad id", "x"]], "source": "cache"})[1]
        try:
            os.environ.pop("CLAUDE_MODELS_FROM_DOCS", None)
            os.environ["CLAUDE_MODELS"] = "[]"
            self.assertEqual(cb.selector_models(), cb.DEFAULT_MODELS)
            self.assertEqual(calls, [])                       # off: the docs module is not even asked
            os.environ["CLAUDE_MODELS_FROM_DOCS"] = "1"
            ids = [m[0] for m in cb.selector_models()]
            self.assertEqual(ids, ["opus", "sonnet", "haiku", "claude-opus-5-6"])      # aliases first, full ids after; the invalid id is dropped
            os.environ["CLAUDE_MODELS"] = json.dumps(["sonnet=S"])
            calls.clear()
            self.assertEqual(cb.selector_models(), [["sonnet", "S"]])
            self.assertEqual(calls, [])                       # an explicit list always wins
        finally:
            cm.get_models = orig_get
            os.environ.pop("CLAUDE_MODELS_FROM_DOCS", None)
            os.environ.pop("CLAUDE_MODELS", None)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=1)
