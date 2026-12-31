"""A session created or moved by ANOTHER session lands in the caller's group unless the name is a real, non-empty other group; a session
the user placed by hand on the page is never moved by a tool.

Run: python bridge/test_grouproot.py <empty temp dir>   (SYNTHETIC groups and session ids; writes only into the temp dir)

Cause covered: a group was renamed without keeping its old name and a tool then made an empty stray group with the old name; the next
create_session of a lead (in the renamed group) with the old name put the new sessions into the stray, away from the lead.
Methods: equivalence-class partitioning of the requested group name (empty / the caller's current name / the caller's old name / another
existing non-empty group / an own group whose only members are archived / an app group by its title override / an unknown name) x
(caller has a group / has none), each with its expected (group, rule) from the contract in metafile.pick_group; a regression case that
replays the stray-group situation above; the three code paths are checked: metafile.pick_group, bridge_service._meta_apply
(create_session) and iface_mcp.t_group (set_group). Negative controls: set_group with an unknown name while the caller has a group is
refused and makes no group; set_group on a session the user placed on the page is refused and changes nothing.
"""
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
_arg = sys.argv[1] if len(sys.argv) > 1 and __name__ == "__main__" and not sys.argv[1].lower().endswith(".py") and not sys.argv[1].startswith("-") else None
if _arg:
    SCRATCH = Path(_arg)
else:
    import tempfile
    SCRATCH = Path(tempfile.mkdtemp(prefix="t_grouproot_"))
shutil.rmtree(SCRATCH, ignore_errors=True)
SCRATCH.mkdir(parents=True)
HOME, APP, BR = SCRATCH / "home", SCRATCH / "app", SCRATCH / "bridge"
META = SCRATCH / "claude_meta.json"
os.environ.update(TEMP=str(SCRATCH), TMP=str(SCRATCH), BRIDGE_DIR=str(BR), BRIDGE_USER_HOME=str(HOME), CLAUDE_APP_DATA=str(APP),
                  IFACE_META_FILE=str(META), BRIDGE_PORT="8899", BRIDGE_STUB_WINDOWS="1", IFACE_URL="http://127.0.0.1:9", CONSOLE_DIRECT="0")
(APP / "claude-code-sessions").mkdir(parents=True)
sys.path.insert(0, str(HERE))
import metafile  # noqa: E402

FAILS = []


def check(cond, what):
    print(("ok:   " if cond else "FAIL: ") + what)
    if not cond:
        FAILS.append(what)


def sid(n):
    return "local_aaaaaaaa-0000-4000-8000-%012d" % n


LEAD = sid(1)


def state():
    """A lead in "Alpha Team" (renamed from "Alpha"), an empty stray own group "Alpha", another real group, a group with only an archived
    member, and an app group whose title is overridden on the page."""
    return {"groups": [{"id": "m_alpha", "name": "Alpha Team"}, {"id": "m_stray", "name": "Alpha"},
                       {"id": "m_beta", "name": "Beta"}, {"id": "m_old", "name": "Fresh"}],
            "group_titles": {"cg-app": "App Renamed"},
            "sessions": {LEAD: {"title": "Lead", "group": "m_alpha", "group_by": "mcp"},
                         sid(2): {"group": "m_alpha"}, sid(3): {"group": "m_beta"}, sid(4): {"group": "m_old", "archived": True},
                         sid(5): {"title": "no group"}}}


def test_pick_group():
    d = state()
    cands = [{"id": "cg-app", "name": "app name"}] + d["groups"]
    cases = [  # (name, caller group, expected id, expected rule)
        ("", "m_alpha", "m_alpha", "caller"),
        ("", None, None, "none"),
        ("alpha team", "m_alpha", "m_alpha", "caller-alias"),
        ("Alpha", "m_alpha", "m_alpha", "caller-stray"),           # REGRESSION: the empty stray never wins over the caller's group
        ("Beta", "m_alpha", "m_beta", "name"),                     # another real (non-empty) group is honoured
        ("app renamed", "m_alpha", "cg-app", "name"),              # app group by its title override
        ("Fresh", "m_alpha", "m_alpha", "caller-stray"),           # only archived members = empty
        ("Brand new", "m_alpha", "m_alpha", "caller-unknown"),     # never a new group while the caller has one
        ("Brand new", None, None, "new"),                          # a caller without a group may make one
        ("Alpha", None, "m_stray", "name"),                        # no caller group: the name decides
    ]
    for name, cg, want, how in cases:
        g, h = metafile.pick_group(d, cands, name, cg)
        check((g or {}).get("id") == want and h == how, "pick_group(%r, caller %s) -> %s/%s (got %s/%s)" % (name, cg, want, how, (g or {}).get("id"), h))
    d["groups"][0]["aliases"] = ["Alpha"]                          # after a rename that kept the old name
    g, h = metafile.pick_group(d, cands, "Alpha", "m_alpha")
    check(g["id"] == "m_alpha" and h == "caller-alias", "an old name of the caller's group beats a stray called that now (%s/%s)" % (g["id"], h))
    check(metafile.group_members(d, "m_old") == 0 and metafile.group_members(d, "m_alpha") == 2, "group_members counts not-archived sessions only")


def test_meta_apply():
    import bridge_service as B
    B.app_groups = lambda: ([], {})
    B.CONSOLE.iface["meta_file"] = str(META)
    metafile.save(str(META), state(), backup_every=0)
    note = B._meta_apply(sid(10), "Helper", "Alpha", caller=LEAD)
    d = metafile.load(str(META))
    check(d["sessions"][sid(10)]["group"] == "m_alpha" and d["sessions"][sid(10)]["group_by"] == "mcp" and note and "empty" in note,
          "REGRESSION create_session: request \"Alpha\" from the lead -> the lead's group, with a note to the lead (%s)" % note)
    n = len(d["groups"])
    note = B._meta_apply(sid(11), "x", "Totally new", caller=LEAD)
    d = metafile.load(str(META))
    check(d["sessions"][sid(11)]["group"] == "m_alpha" and len(d["groups"]) == n and note and "not found" in note,
          "create_session with an unknown name: the caller's group, no group made, a note says so")
    note = B._meta_apply(sid(12), "x", None, caller=LEAD)
    d = metafile.load(str(META))
    check(d["sessions"][sid(12)]["group"] == "m_alpha" and note is None, "create_session without a group name: the caller's group, no note")
    note = B._meta_apply(sid(13), "x", "Beta", caller=LEAD)
    d = metafile.load(str(META))
    check(d["sessions"][sid(13)]["group"] == "m_beta" and note is None, "create_session into another existing group is honoured")
    B._meta_apply(sid(14), "x", "A new project", caller=sid(5))
    d = metafile.load(str(META))
    gid = d["sessions"][sid(14)]["group"]
    check(len(d["groups"]) == n + 1 and d["groups"][-1]["id"] == gid and d["groups"][-1]["name"] == "A new project", "caller without a group: a new group is made")
    B._meta_apply(sid(15), "Only a title", None, caller=None)
    d = metafile.load(str(META))
    check(d["sessions"][sid(15)] == {"title": "Only a title"} and len(d["groups"]) == n + 1, "no caller and no name: only the title is stored (boundary)")


def test_set_group():
    import iface_mcp
    iface_mcp.META = str(META)
    iface_mcp._known = lambda s: True
    iface_mcp.bridge = lambda method, path, body=None: (200, {"groups": [{"id": "cg-app", "name": "App group"}], "sessions": []})
    metafile.save(str(META), state(), backup_every=0)
    iface_mcp.caller_id = lambda: LEAD
    txt, err = iface_mcp.t_group({"session_id": sid(20), "group": "Alpha"})
    d = metafile.load(str(META))
    check(err and "create=true" in txt and not (d["sessions"].get(sid(20)) or {}).get("group"),
          "REGRESSION set_group \"Alpha\" by the lead without create: refused, the session is NOT put into the stray (%s)" % txt)
    n = len(d["groups"])
    txt, err = iface_mcp.t_group({"session_id": sid(21), "group": "Nope"})
    check(err and "create=true" in txt and len(metafile.load(str(META))["groups"]) == n and sid(21) not in metafile.load(str(META))["sessions"],
          "set_group with an unknown name is refused while the caller has a group (negative control: no group, no record)")
    txt, err = iface_mcp.t_group({"session_id": sid(21), "group": "Nope", "create": True})
    d = metafile.load(str(META))
    check(not err and len(d["groups"]) == n + 1 and d["sessions"][sid(21)]["group"] == d["groups"][-1]["id"], "set_group create=true makes the group")
    txt, err = iface_mcp.t_group({"session_id": sid(22), "group": "beta"})
    check(not err and metafile.load(str(META))["sessions"][sid(22)]["group"] == "m_beta", "set_group into another real group works (case-insensitive)")
    txt, err = iface_mcp.t_group({"session_id": sid(22), "group": "app GROUP"})
    check(not err and metafile.load(str(META))["sessions"][sid(22)]["group"] == "cg-app", "a tool-placed session can be moved again by tools (into an app group)")
    # existing group whose only member is archived ("Fresh"): refused without create, honoured with create=true
    iface_mcp.caller_id = lambda: LEAD
    n2 = len(metafile.load(str(META))["groups"])
    txt, err = iface_mcp.t_group({"session_id": sid(25), "group": "Fresh"})
    d = metafile.load(str(META))
    check(err and "create=true" in txt and not (d["sessions"].get(sid(25)) or {}).get("group") and len(d["groups"]) == n2,
          "set_group to an existing EMPTY group without create: error, session not moved (%s)" % txt)
    txt, err = iface_mcp.t_group({"session_id": sid(25), "group": "Fresh", "create": True})
    d = metafile.load(str(META))
    check(not err and d["sessions"][sid(25)]["group"] == "m_old" and len(d["groups"]) == n2, "set_group to an existing EMPTY group with create=true: moved there, no duplicate group")
    txt, err = iface_mcp.t_group({"session_id": sid(25), "group": "alpha team", "create": True})
    d = metafile.load(str(META))
    check(not err and d["sessions"][sid(25)]["group"] == "m_alpha" and len(d["groups"]) == n2,
          "create=true: the caller's own group alias still means the caller's group")
    # caller_id() must not run under the cross-process lock
    state_ = {"in": False, "at_call": None}
    real_locked = metafile.locked

    class _Spy:
        def __init__(self, inner):
            self.i = inner

        def __enter__(self):
            state_["in"] = True
            return self.i.__enter__()

        def __exit__(self, *e):
            state_["in"] = False
            return self.i.__exit__(*e)
    metafile.locked = lambda path: _Spy(real_locked(path))
    iface_mcp.caller_id = lambda: (state_.__setitem__("at_call", state_["in"]), LEAD)[1]
    try:
        iface_mcp.t_group({"session_id": sid(26), "group": "Beta"})
    finally:
        metafile.locked = real_locked
    check(state_["at_call"] is False, "set_group: caller_id() is called outside the metafile lock")
    iface_mcp.caller_id = lambda: ""
    txt, err = iface_mcp.t_group({"session_id": sid(23), "group": "Other new"})
    check(not err and len(metafile.load(str(META))["groups"]) == n + 2, "unknown caller (no group): set_group still makes a new group")
    # the user's own choice on the page is final for tools
    d = metafile.load(str(META))
    d["sessions"][sid(24)] = {"group": "m_beta", "group_by": "page", "group_app": ""}
    metafile.save(str(META), d, backup_every=0)
    txt, err = iface_mcp.t_group({"session_id": sid(24), "group": "Alpha Team"})
    check(err and "by hand" in txt and metafile.load(str(META))["sessions"][sid(24)]["group"] == "m_beta",
          "set_group never moves a session the user placed on the page (negative control) (%s)" % txt)
    txt, err = iface_mcp.t_group({"session_id": sid(24), "group": ""})
    check(err and metafile.load(str(META))["sessions"][sid(24)]["group"] == "m_beta", "... and never takes it out of its group either")
    txt, err = iface_mcp.t_group({"session_id": sid(22), "group": ""})
    rec = metafile.load(str(META))["sessions"].get(sid(22), {})
    check(not err and not any(k in rec for k in ("group", "group_by", "group_app")), "an empty name removes a tool-placed session's group and its markers")


if __name__ == "__main__":
    test_pick_group()
    test_meta_apply()
    test_set_group()
    print("FAILED: %d" % len(FAILS) if FAILS else "ALL OK")
    sys.exit(1 if FAILS else 0)
