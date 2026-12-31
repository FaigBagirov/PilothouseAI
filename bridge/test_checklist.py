"""Checklist tab parser and plan-file lookup (bridge/checklist.py), on synthetic STATUS files under this test's temp folder only.

Method:
  * equivalence classes of the item syntax: table rows (id cell, mark in a cell), "- [ ]" / "- [x]" / "- [~]" boxes, numbered items
    "7. [~] text", bullets with a leading sign (no-entry = blocked, warning = needs_owner), plain bullets, prose (not an item), the legend line
    (not an item), callout quotes (kept, not counted) and plain quotes (dropped);
  * precedence rules (state transitions of one item): a mark in the item beats the heading; both leading signs -> needs_owner; an open box
    inside a "needs owner" section needs the owner; [x] there stays done;
  * heading words: the English defaults; a CHECKLIST_WORDS list replaces them (positive control with words of another language, written as
    JSON \\u escapes) and a broken value falls back to the defaults (negative control);
  * boundary values of the line numbers (first line, heading line, the implicit first section);
  * plan-file lookup: the session folder always; parent folders ONLY while inside an [fs] root (negative control: empty roots -> the parent's
    STATUS.md is not found; positive control: the parent is inside a root -> found); the nearest folder wins; a worktree's main checkout
    (positive control with git's back-link; negative control with a forged .git file); a `.claude` junction to a foreign folder is not
    followed (created with `cmd /c mklink /J` in the temp folder, removed with `cmd /c rmdir`); a STATUS file with a secret-looking
    location (inside an app-private folder) is refused; the size cap (boundary: MAX_BYTES + 1 refused);
  * TodoWrite: the last call wins, unknown statuses become pending, a broken line is skipped.
Basis: the contract in the checklist.py docstring (ported from the production parser, with the owner-specific state renamed to
needs_owner); no numeric threshold besides the module's own MAX_BYTES.

Usage:  python bridge/test_checklist.py <empty temp dir>
"""
import json, os, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
tmp = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "_tmp_checklist").resolve()
IS_WIN = os.name == "nt"
JLINK = tmp / "J" / ".claude"
if os.path.lexists(JLINK):
    subprocess.run(["cmd", "/c", "rmdir", str(JLINK)], capture_output=True) if IS_WIN else os.unlink(JLINK)
shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir(parents=True)
for k in ("FS_ROOTS", "FS_PRIVATE", "CHECKLIST_WORDS"):
    os.environ.pop(k, None)
import checklist  # noqa: E402
import fsroots  # noqa: E402

fails, passed = [], 0


def check(name, cond, info=""):
    global passed
    if cond:
        passed += 1
    else:
        fails.append(name)
        print("FAIL " + name + ((" :: " + str(info)[:300]) if info else ""))


DONE, WAIT, WRENCH, PAUSE, CROSS, STOP, WARN = "✅", "\U0001F7E1", "\U0001F527", "⏸", "❌", "⛔", "⚠"

check("the web and bridge copies of fsroots.py are identical",
      (HERE / "fsroots.py").read_bytes() == (HERE.parent / "web" / "fsroots.py").read_bytes())

SAMPLE = """# Plan title

Legend: %(d)s done, %(w)s waits, %(r)s work

## 1. Done

| # | Request | When |
|---|---|---|
| 1 | First thing | day 1 |
| 2 | Second `code` thing | day 2 |

## 2. Done, waiting for deploy (%(w)s)

| # | Request | State |
|---|---|---|
| 26 | Waiting thing | %(w)s ready |
| 27 | Marked in cell | %(d)s finished anyway |

## 3. In progress (%(r)s)

| # | Request | Who |
|---|---|---|
| 28 | Work thing | exec A |

## 4. Postponed

| # | Request | What |
|---|---|---|
| 37 | Later thing | your OK |

## 5. Closed by decision
- 45. Closed by decision

## Todo list
- [ ] open box
- [x] closed box
- %(c)s not started bullet
- plain bullet

## Prose
Just words, no items.
""" % {"d": DONE, "w": WAIT, "r": WRENCH, "c": CROSS}
r = checklist.parse_markdown(SAMPLE)
c = r["counts"]
check("title", r["title"] == "Plan title", r["title"])
check("counts", c == {"done": 4, "waiting": 1, "in_work": 1, "postponed": 1, "todo": 2, "blocked": 0, "needs_owner": 0, "other": 2}, c)
check("prose section dropped", all(s["title"] != "Prose" for s in r["sections"]))
sec2 = r["sections"][1]
check("heading mark stripped", WAIT not in sec2["title"] and sec2["title"].startswith("2. Done, waiting for deploy"), sec2["title"])
check("cell mark beats heading", [i["state"] for i in sec2["items"]] == ["waiting", "done"], sec2["items"])
check("cell mark stripped, id split", sec2["items"][0]["id"] == "26" and sec2["items"][0]["text"] == "Waiting thing" and sec2["items"][0]["detail"] == "ready", sec2["items"][0])
check("words give state", [x["state"] for x in r["sections"][0]["items"]] == ["done", "done"] and r["sections"][3]["items"][0]["state"] == "postponed")
check("header and separator are not items", all(i["text"] not in ("Request", "---") for x in r["sections"] for i in x["items"]))
check("line numbers: first table row is line 9", r["sections"][0]["items"][0]["line"] == 9, r["sections"][0]["items"][0])

NUM = """# Status

Legend: [x] done, [~] in progress, [ ] not started, %(s)s blocked, %(n)s needs owner

## %(n)s Needs owner
1. %(n)s ask one
2. [ ] %(n)s ask two (combined)

## Done
3. [x] done thing
4. [x] done even with a late sign %(s)s

## In progress
5. [~] working thing

## Planned, not started
6. [ ] not started thing
7. [ ] second

## Someday
8. %(s)s blocked thing (blocked by X)
9. %(s)s️ blocked with variation selector

## Old format
- [x] old done
- [ ] old open
- [~] old work
""" % {"s": STOP, "n": WARN}
nr = checklist.parse_markdown(NUM)
ni = [(i["id"], i["state"], i["text"]) for x in nr["sections"] for i in x["items"]]
exp = [("1", "needs_owner", "ask one"), ("2", "needs_owner", "ask two (combined)"), ("3", "done", "done thing"), ("4", "done", "done even with a late sign " + STOP),
       ("5", "in_work", "working thing"), ("6", "todo", "not started thing"), ("7", "todo", "second"), ("8", "blocked", "blocked thing (blocked by X)"),
       ("9", "blocked", "blocked with variation selector"), ("", "done", "old done"), ("", "todo", "old open"), ("", "in_work", "old work")]
check("numbered items: id, state, text", ni == exp, ni)
check("numbered counts", nr["counts"] == {"done": 3, "waiting": 0, "in_work": 2, "postponed": 0, "todo": 3, "blocked": 2, "needs_owner": 2, "other": 0}, nr["counts"])
check("the owner state is called needs_owner", "needs_owner" in checklist.STATES and nr["counts"].get("needs_owner") == 2)
nr2 = checklist.parse_markdown("## %s Needs owner\n1. [ ] plain open in the owner section\n2. %s %s both signs\n3. [x] answered\n\n## Planned\n4. [ ] plain open\n" % (WARN, STOP, WARN))
check("owner section: open item needs the owner, both signs -> needs_owner, [x] stays done, plain [ ] elsewhere is todo",
      [i["state"] for x in nr2["sections"] for i in x["items"]] == ["needs_owner", "needs_owner", "done", "todo"], nr2["sections"])
check("legend line is not an item", all("Legend" not in i["text"] for x in nr["sections"] for i in x["items"]))
check("heading sign stripped", nr["sections"][0]["title"] == "Needs owner" and nr["sections"][0]["state"] == "needs_owner", nr["sections"][0]["title"])

# heading words from the config
WORDS_DOC = "## \u0441\u0434\u0435\u043b\u0430\u043d\u043e\n- a\n## in progress\n- b\n"
check("default words: an unknown-language heading gives no state", [i["state"] for x in checklist.parse_markdown(WORDS_DOC)["sections"] for i in x["items"]] == ["other", "in_work"])
os.environ["CHECKLIST_WORDS"] = json.dumps(["\u0441\u0434\u0435\u043b\u0430\u043d\u043e=done", "in progress=in_work", "bad entry", "x=nonsense"])
check("CHECKLIST_WORDS: words of another language map headings", [i["state"] for x in checklist.parse_markdown(WORDS_DOC)["sections"] for i in x["items"]] == ["done", "in_work"])
check("CHECKLIST_WORDS: entries without '=' or with an unknown state are ignored", [w for w, s in checklist.heading_words()] == ["\u0441\u0434\u0435\u043b\u0430\u043d\u043e", "in progress"])
os.environ["CHECKLIST_WORDS"] = "not json"
check("CHECKLIST_WORDS broken -> the defaults (negative control)", ("done", "done") in checklist.heading_words() and len(checklist.heading_words()) == len(checklist.DEFAULT_WORDS))
os.environ.pop("CHECKLIST_WORDS")

CALL = "# T\n\n> [!NOTE] before any heading\n\n## Sec A\n> [!WARNING] Risk **x**\n> second line\n> - a\n> - b\n\n- [ ] 1. open item\n> plain quote is dropped\n- [x] 2. done item\n\n## Only callout\n  > [!TIP]\n  > body\n\n## Empty\n"
r = checklist.parse_markdown(CALL)
secs = {x["title"]: x for x in r["sections"]}
check("callout: sections kept (callout-only too, empty dropped)", set(secs) == {"", "Sec A", "Only callout"}, list(secs))
check("callout: block carries its quote lines", secs["Sec A"]["callouts"][0]["md"] == "> [!WARNING] Risk **x**\n> second line\n> - a\n> - b", secs["Sec A"].get("callouts"))
check("callout: not an item and not counted", len(secs["Sec A"]["items"]) == 2 and sum(r["counts"].values()) == 2, r["counts"])
check("callout: plain blockquote dropped, item states unchanged", [i["state"] for i in secs["Sec A"]["items"]] == ["todo", "done"])
LN = "# T\n\nintro\n## Sec A\n- [ ] 1. a\n\n## Sec B\n> [!NOTE] n\n- [x] 2. b\n"
r = checklist.parse_markdown(LN)
check("line numbers: sections carry the line of their heading", [(x["title"], x["line"]) for x in r["sections"]] == [("Sec A", 4), ("Sec B", 7)])
check("line numbers: items and callouts keep theirs", r["sections"][0]["items"][0]["line"] == 5 and r["sections"][1]["callouts"][0]["line"] == 8 and r["sections"][1]["items"][0]["line"] == 9)
check("line numbers: boundary, the implicit first section is line 1", checklist.parse_markdown("- [ ] 1. no heading\n")["sections"][0]["line"] == 1)
check("raw HTML stays text in item fields", checklist.parse_markdown("- <script>alert(1)</script>\n")["sections"][0]["items"][0]["text"] == "<script>alert(1)</script>")

# ---- TodoWrite
tp = tmp / "t.jsonl"
T = "2026-01-01T10:00:0%dZ"
recs = [
    {"type": "assistant", "timestamp": T % 1, "message": {"content": [{"type": "tool_use", "id": "a", "name": "TodoWrite", "input": {"todos": [{"content": "old", "status": "pending"}]}}]}},
    {"type": "user", "timestamp": T % 2, "message": {"content": "mention TodoWrite in text"}},
    {"type": "assistant", "timestamp": T % 3, "message": {"content": [{"type": "text", "text": "x"}, {"type": "tool_use", "id": "b", "name": "TodoWrite", "input": {"todos": [
        {"content": "step one", "status": "completed", "activeForm": "Doing one"}, {"content": "step two", "status": "in_progress", "activeForm": "Doing two"},
        {"content": "step three", "status": "weird"}, {"status": "pending"}]}}]}},
]
tp.write_text("".join(json.dumps(x) + "\n" for x in recs) + "{broken json TodoWrite\n", encoding="utf-8")
todos, ts = checklist.latest_todos(str(tp))
check("last TodoWrite wins", [t["content"] for t in todos] == ["step one", "step two", "step three"], todos)
check("statuses (unknown -> pending)", [t["status"] for t in todos] == ["completed", "in_progress", "pending"], todos)
check("timestamp", ts == T % 3, ts)
check("no transcript", checklist.latest_todos(None) == ([], None))


# ---- plan-file lookup
def w(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


main = tmp / "Main"
ps = w(main / ".claude" / "STATUS.md", "# P\n## Done\n- [x] one\n")
(main / "src" / "deep").mkdir(parents=True)
deep = str(main / "src" / "deep")
realp = str(ps.resolve())

b = checklist.build(deep, None)
check("empty [fs] roots: the parent's STATUS.md is NOT searched (negative control)", b["file"] is None and b["file_error"] is None, b["file"])
w(main / "src" / "deep" / "STATUS.md", "- [ ] own\n")
b = checklist.build(deep, None)
check("the session folder itself is always searched", b["file"] and b["file"]["name"] == "STATUS.md" and "deep" in b["file"]["path"], b["file"])
os.remove(main / "src" / "deep" / "STATUS.md")

os.environ["FS_ROOTS"] = str(tmp)
b = checklist.build(deep, str(tp))
check("parent inside a root: found by walking up", b["file"] and b["file"]["path"] == realp and not b["file_error"], (b["file"], b["file_error"]))
check("build: todos too", len(b["todos"]) == 3)
own = w(main / "src" / "STATUS-own.md", "- [ ] own\n")
b = checklist.build(deep, None)
check("the nearest folder wins", b["file"] and b["file"]["name"] == "STATUS-own.md", b["file"])
os.remove(own)
os.environ["FS_ROOTS"] = str(main / "src")
b = checklist.build(deep, None)
check("boundary: the walk stops at the root (Main is outside root Main/src)", b["file"] is None, b["file"])
os.environ["FS_ROOTS"] = str(tmp)

# worktree elsewhere (git back-link) and a forged .git file
gd = main / ".git" / "worktrees" / "wt2"
gd.mkdir(parents=True)
wt2 = tmp / "elsewhere_wt"; wt2.mkdir()
(gd / "commondir").write_text("../..\n"); (gd / "gitdir").write_text(str(wt2 / ".git") + "\n"); (wt2 / ".git").write_text("gitdir: " + str(gd) + "\n")
os.environ["FS_ROOTS"] = str(main) + os.pathsep + str(wt2)
b = checklist.build(str(wt2), None)
check("main checkout of a worktree elsewhere (inside a root)", b["file"] and b["file"]["path"] == realp, (b["file"], b["file_error"]))
os.environ["FS_ROOTS"] = str(wt2)
b = checklist.build(str(wt2), None)
check("main checkout outside every root is not used", b["file"] is None, b["file"])
os.environ["FS_ROOTS"] = str(tmp)
forged = tmp / "forged_wt"; forged.mkdir()
(forged / ".git").write_text("gitdir: " + str(gd) + "\n")
os.environ["FS_ROOTS"] = str(main) + os.pathsep + str(forged)
b = checklist.build(str(forged), None)
check("forged .git file: main checkout not used", b["file"] is None, b["file"])
os.environ["FS_ROOTS"] = str(tmp)

# a private folder inside a root (a project without a git root, so only the [fs] rules can allow its parent's file)
p2 = tmp / "P2"
w(p2 / ".claude" / "STATUS.md", "- [ ] x\n"); (p2 / "src").mkdir()
b = checklist.build(str(p2 / "src"), None)
check("positive control: the parent's STATUS.md inside a root is found", b["file"] is not None, b["file_error"])
os.environ["FS_PRIVATE"] = str(p2)
b = checklist.build(str(p2 / "src"), None)
check("STATUS.md inside an app-private folder is refused", b["file"] is None, b["file"])
os.environ.pop("FS_PRIVATE")

# a .claude junction to a foreign folder
foreign = tmp / "foreign"
w(foreign / "STATUS.md", "- leak\n")
(tmp / "J" / "sub").mkdir(parents=True)
try:
    if IS_WIN:
        mk = subprocess.run(["cmd", "/c", "mklink", "/J", str(JLINK), str(foreign)], capture_output=True)
        ok = mk.returncode == 0
    else:
        os.symlink(str(foreign), str(JLINK)); ok = True
    check("junction created in the temp folder", ok)
    if ok:
        b = checklist.build(str(tmp / "J" / "sub"), None)
        check("junction .claude: the foreign STATUS is not used", b["file"] is None, b["file"])
finally:
    if os.path.lexists(JLINK):
        subprocess.run(["cmd", "/c", "rmdir", str(JLINK)], capture_output=True) if IS_WIN else os.unlink(JLINK)

# size cap
big = tmp / "Big"
(big / ".claude").mkdir(parents=True)
(big / ".claude" / "STATUS.md").write_bytes(b"x" * (checklist.MAX_BYTES + 1))
b = checklist.build(str(big), None)
check("boundary: MAX_BYTES + 1 -> too big", b["file"] is None and "too big" in (b["file_error"] or ""), b["file_error"])
(big / ".claude" / "STATUS.md").write_bytes(b"- x\n" * (checklist.MAX_BYTES // 4))
b = checklist.build(str(big), None)
check("boundary: exactly MAX_BYTES is read", b["file"] is not None and not b["file_error"], b["file_error"])
b = checklist.build(str(tmp / "no-such-dir"), None)
check("no folder: no file, no error", b["file"] is None and b["file_error"] is None)

print("\n%d passed, %d failed" % (passed, len(fails)))
sys.exit(1 if fails else 0)
