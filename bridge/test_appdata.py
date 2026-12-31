"""Tests of appdata.py (the resolver of the Claude desktop app data folder) on fake folder trees (no real profile is read).

Run: python bridge/test_appdata.py <empty temp dir>   (everything is written inside that folder)

Methods:
  * equivalence classes of the folder layout: old layout only (MSIX Packages), new layout only (Claude-Data), both (each one fresher),
    %APPDATA% only, none at all, an old folder that holds only the marker file the app leaves behind after a move;
  * negative controls for the warning: "not found" only when nothing exists; a folder without session records and a stale folder get
    their OWN message (never a false "not found"); a stale folder with fresh live files of the app, or with the app not running, is fine;
  * state transition: a move of the data is picked up without a restart, and the cache window (REFRESH_S) is respected on both sides;
  * the CLAUDE_APP_DATA override wins; the config file is picked on its own freshness;
  * the bridge/ and web/ copies are identical.
Ages used (60 s, 3 h, 3 days) are chosen to fall clearly on one side of appdata.STALE_S (24 h, its basis is stated in appdata.py);
they are inputs, not pass/fail thresholds.
"""
import os
import shutil
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import appdata  # noqa: E402

if len(sys.argv) < 2:
    sys.exit("usage: test_appdata.py <temp dir>")
TMP = Path(sys.argv.pop(1)) / "unit"
shutil.rmtree(TMP, ignore_errors=True)


def make_data(base, rel, age_s, with_config=True, with_session=True):
    """<base>/<rel>/claude-code-sessions/acc/org/local_x.json (+ claude_desktop_config.json), every file `age_s` seconds old."""
    root = base / rel
    root.mkdir(parents=True, exist_ok=True)
    files = []
    if with_session:
        d = root / appdata.SESSIONS_NAME / "acc" / "org"
        d.mkdir(parents=True, exist_ok=True)
        files.append(d / "local_x.json")
        files[-1].write_text("{}", encoding="utf-8")
    if with_config:
        (root / appdata.CONFIG_NAME).write_text("{}", encoding="utf-8")
        files.append(root / appdata.CONFIG_NAME)
    t = time.time() - age_s
    for f in files:
        os.utime(f, (t, t))
    if with_session:                                       # the folders too (a folder keeps the time of its last entry change)
        for d in [root / appdata.SESSIONS_NAME / "acc" / "org", root / appdata.SESSIONS_NAME / "acc", root / appdata.SESSIONS_NAME]:
            os.utime(d, (t, t))
    return root


OLD = Path("Packages") / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude"
NEW = Path("Claude-Data") / "claude_pzs8sxrjxfjjc"


class T(unittest.TestCase):
    def setUp(self):
        self.local = TMP / self._testMethodName / "Local"
        self.roam = TMP / self._testMethodName / "Roaming"
        shutil.rmtree(TMP / self._testMethodName, ignore_errors=True)
        self.local.mkdir(parents=True)
        self.roam.mkdir(parents=True)
        os.environ.pop("CLAUDE_APP_DATA", None)
        appdata._last_report["state"] = None
        self.logs = []
        appdata.warn_hook = self.logs.append
        self._run = appdata._app_running
        appdata._app_running = lambda: True              # "the Claude app is running"

    def tearDown(self):
        appdata._app_running = self._run
        appdata.warn_hook = None

    def r(self, **kw):
        return appdata.resolve(local=self.local, roaming=self.roam, force=True, **kw)

    def test_old_layout_only(self):
        make_data(self.local, OLD, 60)
        v = self.r()
        self.assertEqual(v["dir"], self.local / OLD)
        self.assertEqual(v["sessions"], self.local / OLD / "claude-code-sessions")
        self.assertEqual(v["config"], self.local / OLD / "claude_desktop_config.json")
        self.assertTrue(v["ok"])
        self.assertEqual(self.logs, [])

    def test_new_layout_only(self):
        make_data(self.local, NEW, 60)
        v = self.r()
        self.assertEqual(v["dir"], self.local / NEW)
        self.assertEqual(v["config"], self.local / NEW / "claude_desktop_config.json")
        self.assertTrue(v["ok"])

    def test_both_new_is_fresher(self):
        make_data(self.local, OLD, 3 * 3600)
        make_data(self.local, NEW, 30)
        v = self.r()
        self.assertEqual(v["dir"], self.local / NEW)
        self.assertEqual(v["config"], self.local / NEW / "claude_desktop_config.json")

    def test_both_old_is_fresher(self):
        make_data(self.local, OLD, 30)
        make_data(self.local, NEW, 3 * 3600)
        self.assertEqual(self.r()["dir"], self.local / OLD)

    def test_old_holds_only_a_marker(self):                      # what an app update that moved the data leaves behind
        root = self.local / OLD
        root.mkdir(parents=True)
        (root / ".user-data-left.claude_pzs8sxrjxfjjc").write_text("", encoding="utf-8")
        make_data(self.local, NEW, 120)
        v = self.r()
        self.assertEqual(v["dir"], self.local / NEW)
        self.assertTrue(v["ok"])
        self.assertEqual(appdata.status(local=self.local, roaming=self.roam)["path"], str(self.local / NEW))

    def test_roaming_appdata_candidate(self):
        make_data(self.roam, Path("Claude"), 45)
        self.assertEqual(self.r()["dir"], self.roam / "Claude")

    def test_none(self):
        v = self.r()
        self.assertIsNone(v["dir"])
        self.assertFalse(v["ok"])
        self.assertIn("not found", v["warning"])
        st = appdata.status(local=self.local, roaming=self.roam)
        self.assertFalse(st["ok"])
        self.assertIsNone(st["path"])
        self.assertIn("groups and app sessions may be missing", st["message"])
        self.assertTrue(str(appdata.find_app_sessions_dir(local=self.local, roaming=self.roam)).endswith("claude-code-sessions"))   # never raises
        self.assertIsNone(appdata.find_app_config(local=self.local, roaming=self.roam))
        self.assertEqual(len(self.logs), 1)                     # one loud line ...
        self.r()
        self.assertEqual(len(self.logs), 1)                     # ... and not one per call

    def test_stale_with_running_app_warns(self):
        make_data(self.local, NEW, 3 * 86400)
        v = self.r()
        self.assertFalse(v["ok"])
        self.assertIn("running", v["warning"])
        self.assertEqual(v["dir"], self.local / NEW)             # still used, but flagged
        self.assertEqual(len(self.logs), 1)

    def _live(self, root, name, age_s):
        f = root / name
        if name == "Network":
            f.mkdir(exist_ok=True)
        else:
            f.write_text("{}", encoding="utf-8")
        t = time.time() - age_s
        os.utime(f, (t, t))

    def test_stale_sessions_but_live_files_fresh_is_ok(self):      # the owner works from the web for days; the app still writes config.json / Network / Preferences
        root = make_data(self.local, NEW, 3 * 86400)
        self._live(root, "config.json", 600)
        self._live(root, "Network", 60)
        v = self.r()
        self.assertTrue(v["ok"], v["warning"])
        self.assertIsNone(appdata.status(local=self.local, roaming=self.roam)["message"])

    def test_stale_message_matches_case(self):
        make_data(self.local, NEW, 3 * 86400)                     # app running, nothing live is fresh either
        st = appdata.status(local=self.local, roaming=self.roam)
        self.assertFalse(st["ok"])
        self.assertEqual(st["kind"], "stale")
        self.assertNotIn("not found", st["message"])
        self.assertIn("72 h", st["message"])

    def test_no_sessions_message_matches_case(self):
        make_data(self.local, NEW, 60, with_session=False)
        st = appdata.status(local=self.local, roaming=self.roam)
        self.assertEqual(st["kind"], "no_sessions")
        self.assertNotIn("not found", st["message"])
        self.assertIn("no session records", st["message"])

    def test_not_found_kind(self):
        st = appdata.status(local=self.local, roaming=self.roam)
        self.assertEqual(st["kind"], "not_found")

    def test_stale_without_app_is_fine(self):
        appdata._app_running = lambda: False
        make_data(self.local, NEW, 3 * 86400)
        self.assertTrue(self.r()["ok"])

    def test_move_is_picked_up_without_restart(self):
        make_data(self.local, OLD, 20)
        self.assertEqual(self.r()["dir"], self.local / OLD)
        make_data(self.local, NEW, 5)                            # the app moved its data
        shutil.rmtree(self.local / OLD)
        v = self.r()
        self.assertEqual(v["dir"], self.local / NEW)
        self.assertTrue(any("changed" in m for m in self.logs))

    def test_cache_and_refresh(self):
        make_data(self.local, OLD, 20)
        a = appdata.resolve(local=self.local, roaming=self.roam, force=True, now=1000.0)
        shutil.rmtree(self.local / OLD)
        make_data(self.local, NEW, 5)
        b = appdata.resolve(local=self.local, roaming=self.roam, now=1000.0 + appdata.REFRESH_S - 1)
        self.assertIs(a, b)                                       # cached inside the window
        c = appdata.resolve(local=self.local, roaming=self.roam, now=1000.0 + appdata.REFRESH_S + 1)
        self.assertEqual(c["dir"], self.local / NEW)

    def test_env_override_wins(self):
        make_data(self.local, NEW, 5)
        other = make_data(TMP / self._testMethodName, Path("custom"), 4000)
        os.environ["CLAUDE_APP_DATA"] = str(other)
        try:
            v = self.r()
            self.assertEqual(v["dir"], other)
            self.assertEqual(v["sessions"], other / "claude-code-sessions")
        finally:
            os.environ.pop("CLAUDE_APP_DATA", None)

    def test_config_from_freshest_candidate(self):
        make_data(self.local, OLD, 10, with_session=False)       # only a (fresh) config here
        make_data(self.local, NEW, 600)
        v = self.r()
        self.assertEqual(v["dir"], self.local / NEW)             # sessions decide the data folder
        self.assertEqual(v["config"], self.local / OLD / "claude_desktop_config.json")   # the config is picked on its own mtime

    def test_copies_identical(self):
        web = HERE.parent / "web" / "appdata.py"
        self.assertEqual((HERE / "appdata.py").read_bytes().replace(b"\r\n", b"\n"), web.read_bytes().replace(b"\r\n", b"\n"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
