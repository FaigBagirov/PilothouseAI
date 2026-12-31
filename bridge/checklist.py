"""Checklist tab of the Claude page's side panel: a session's plan file (STATUS*.md) parsed into items, plus the session's live todo list.

Source 1 - the plan file: the newest `STATUS*.md` in `<folder>/.claude/` or `<folder>/` of the nearest folder that has one, searched in
  the session folder, then its parent folders while they lie inside one of the [fs] roots (fsroots.py; empty roots = only the session folder
  itself), then the main checkout of a git worktree when that lies inside a root. A file outside the session folder / its git root must pass
  the file viewer's rules (fsroots.check_real: inside a root, no secret name, not an app folder). .md only, at most MAX_BYTES.
Source 2 - the latest TodoWrite call in the transcript (todos with status pending / in_progress / completed).
Read-only. Python standard library only. Every problem is returned as a text in "file_error" / "todos_error" (the page shows it).

Item states: done / waiting (done, waits for deploy) / in_work / postponed / todo / blocked / needs_owner (needs the project owner's action or
decision) / other (no mark and no hint from the section heading).
Marks: check marks = done, yellow circle = waiting, wrench = in_work, pause = postponed, cross = todo, no-entry sign = blocked, warning sign =
needs_owner; boxes `[x]` done, `[~]` in_work, `[ ]` todo. Numbered items `7. [~] text` / `5. <no-entry> text` keep their number as the item id.
The blocked / needs_owner signs count at the START of a list item (after the box) or anywhere in a heading / table row.
Heading words: a heading without a mark takes its state from the first phrase of CHECKLIST_WORDS it contains (see heading_words()).
"""
import json
import os
import re
from pathlib import Path

import fsroots

MAX_BYTES = 1024 * 1024                  # plan file size limit
TODO_TAIL = 16 * 1024 * 1024             # how much of the transcript tail is searched for the last TodoWrite
STATES = ("done", "waiting", "in_work", "postponed", "todo", "blocked", "needs_owner", "other")

_MARKS = (("✅", "done"), ("✔", "done"), ("\U0001F7E1", "waiting"), ("\U0001F527", "in_work"), ("⏸", "postponed"), ("❌", "todo"),
          ("⛔", "blocked"), ("⚠", "needs_owner"))
_BOX = re.compile(r"^\s*(?:[-*+]|(\d+)[.)])\s+\[( |x|X|~)\]\s*(.*)$")
_BULLET = re.compile(r"^\s*(?:[-*+]|(\d+)[.)])\s+(.*)$")
_BOXSTATE = {" ": "todo", "x": "done", "X": "done", "~": "in_work"}
_HEAD = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_QUOTE = re.compile(r"^\s*>")
_CALLOUT = re.compile(r"^\s*>\s?\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]", re.I)
_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_ID = re.compile(r"^#?\s*(\d+[a-z]?)\.?$")
# Default heading words (lower case; the first hit in this order wins). [checklist] words in config.toml replaces the list; each entry is
# "phrase=state" with a state from STATES, so headings in any language can be mapped (env CHECKLIST_WORDS, a JSON list of such strings).
DEFAULT_WORDS = ("waiting for deploy=waiting", "in work=in_work", "in progress=in_work", "postponed=postponed", "not started=todo",
                 "needs owner=needs_owner", "blocked=blocked", "done=done")


class ChecklistError(Exception):
    """A problem the user must see (bad path, too big, not readable)."""


def heading_words():
    raw = os.environ.get("CHECKLIST_WORDS", "").strip()
    items = DEFAULT_WORDS
    if raw:
        try:
            v = json.loads(raw)
            if isinstance(v, list):
                items = v
        except ValueError:
            print("checklist: CHECKLIST_WORDS is not a JSON list; the default words are used", flush=True)
    out = []
    for it in items:
        if isinstance(it, str) and "=" in it:
            w, st = it.rsplit("=", 1)
            w, st = w.strip().lower(), st.strip()
            if w and st in STATES:
                out.append((w, st))
    return out


def mark_state(text, marks=None):
    """(state, text without the mark) when the text contains a state mark; else (None, text)."""
    for ch, st in (marks or _MARKS):
        if ch in text:
            return st, re.sub(r"\s{2,}", " ", text.replace(ch, "", 1).replace("️", "")).strip(" \t·-")
    return None, text.strip()


def _box_state(box, section):
    """State of a `[ ]` / `[x]` / `[~]` item without a sign of its own; an open `[ ]` inside a "needs owner" section needs the owner too."""
    st = _BOXSTATE[box]
    return "needs_owner" if st == "todo" and section["state"] == "needs_owner" else st


def lead_state(text):
    """Like mark_state, but the blocked / needs_owner signs count only at the START of the text. Both signs: needs_owner wins."""
    t, st = text.lstrip(), None
    while True:
        for ch, s2 in _MARKS[-2:]:
            if t.startswith(ch):
                st = "needs_owner" if "needs_owner" in (st, s2) else s2
                t = t[len(ch):].lstrip("️ \t")
                break
        else:
            break
    if st:
        return st, t.strip(" \t·-")
    return mark_state(text, _MARKS[:-2])


def word_state(heading, words=None):
    low = heading.lower()
    for w, st in (heading_words() if words is None else words):
        if w in low:
            return st
    return None


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def parse_markdown(text):
    """Markdown -> {"title", "sections": [{"title", "state", "line", "items": [{"id", "text", "detail", "state", "line"}], "callouts"?}], "counts"}.
    Items: table body rows, "- [ ]" / "- [x]" items and bullets. A mark inside the item wins over the mark / words of the nearest heading.
    Callout blockquotes (`> [!NOTE]` ...) go to section["callouts"] (not items, not counted). Plain paragraphs are not items."""
    words = heading_words()
    title, sections, cur = "", [], None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        n = i + 1
        i += 1
        h = _HEAD.match(raw)
        if h:
            level, name = len(h.group(1)), h.group(2).strip()
            if level == 1 and not title:
                title = name
                continue
            hs, clean = mark_state(name)
            cur = {"title": clean if hs else name, "state": hs or word_state(name, words), "items": [], "line": n}
            sections.append(cur)
            continue
        if cur is None:
            cur = {"title": "", "state": None, "items": [], "line": n}
            sections.append(cur)
        if _QUOTE.match(raw):
            block = [raw.lstrip()]
            while i < len(lines) and _QUOTE.match(lines[i]):
                block.append(lines[i].lstrip())
                i += 1
            if _CALLOUT.match(block[0]):
                cur.setdefault("callouts", []).append({"md": "\n".join(block), "line": n})
            continue
        if raw.lstrip().startswith("|"):
            if i < len(lines) and not _SEP.match(raw) and _SEP.match(lines[i]) and "|" in lines[i]:        # this row is a table header
                i += 1
                continue
            if _SEP.match(raw):
                continue
            cells = _cells(raw)
            if not any(cells):
                continue
            item_id = ""
            m = _ID.match(cells[0]) if cells else None
            if m:
                item_id, cells = m.group(1), cells[1:]
            st, _ = mark_state(" ".join(cells))
            main, detail = "", []
            for c in cells:
                cs, ct = mark_state(c)
                if not ct:
                    continue
                if not main:
                    main = ct
                else:
                    detail.append(ct)
            cur["items"].append({"id": item_id, "text": main, "detail": " · ".join(detail), "state": st or cur["state"] or "other", "line": n})
            continue
        b = _BOX.match(raw)
        if b:
            st, txt = lead_state(b.group(3).strip())
            cur["items"].append({"id": b.group(1) or "", "text": txt, "detail": "", "state": st or _box_state(b.group(2), cur), "line": n})
            continue
        b = _BULLET.match(raw)
        if b:
            st, txt = lead_state(b.group(2))
            if txt:
                cur["items"].append({"id": b.group(1) or "", "text": txt, "detail": "", "state": st or cur["state"] or "other", "line": n})
    sections = [s for s in sections if s["items"] or s.get("callouts")]
    counts = {k: 0 for k in STATES}
    for s in sections:
        for it in s["items"]:
            counts[it["state"]] += 1
    return {"title": title, "sections": sections, "counts": counts}


# ---------------------------------------------------------------- files

def git_root(cwd):
    p = Path(cwd).resolve()
    for d in [p, *p.parents][:fsroots.MAX_SEGS + 1]:          # bounded walk (review remark)
        if (d / ".git").exists():
            return d
    return None


def session_roots(cwd):
    """The session folder and its git root: the plan may live anywhere inside them."""
    roots = []
    if cwd and os.path.isdir(cwd):
        roots.append(Path(cwd).resolve())
        g = git_root(cwd)
        if g and g not in roots:
            roots.append(g)
    return roots


def _worktree_main(root):
    """Main checkout folder of the git worktree whose root is `root` (its .git is a file "gitdir: <main>/.git/worktrees/<name>"), else None."""
    g = Path(root) / ".git"
    try:
        if g.is_symlink() or not g.is_file():
            return None
        m = re.match(r"gitdir:\s*(.+)", g.read_text(encoding="utf-8", errors="replace")[:4096].strip())
        if not m:
            return None
        gd = Path(m.group(1).strip())
        if not gd.is_absolute():
            gd = Path(root) / gd
        back = gd / "gitdir"
        if not back.is_file() or Path(back.read_text(encoding="utf-8", errors="replace").strip()).resolve() != g.resolve():
            return None                                        # git's own back-link must name this .git file (a hand-made .git file is not trusted)
        cd = gd / "commondir"
        common = (gd / cd.read_text(encoding="utf-8", errors="replace").strip()).resolve() if cd.is_file() else gd.resolve()
    except (OSError, ValueError):
        return None
    return common.parent if common.name == ".git" and common.parent.is_dir() else None


def _is_status(real):
    return real.suffix.lower() == ".md" and real.name.upper().startswith("STATUS")


def _in_fs_roots(d):
    return any(fsroots.inside(str(d), r) for r in fsroots.roots())


def _has_status(dirs):
    """A real STATUS*.md lies directly in one of the folders (a symlinked / junction file does not count)."""
    for d in dirs:
        try:
            if any(f.is_file() and _is_status(f.resolve()) and f.resolve().parent == d.resolve() for f in d.glob("STATUS*.md")):
                return True
        except OSError:
            continue
    return False


def plan_dirs(cwd):
    """Folders searched for STATUS*.md: [<d>/.claude, <d>] of the nearest d that has one. Candidates: the session folder; its parents while
    they lie inside an [fs] root (at most fsroots.MAX_SEGS levels); the main checkout of a git worktree when inside a root. None has one ->
    those of the session folder."""
    base = Path(cwd).resolve()
    levels = [base]
    for p in list(base.parents)[:fsroots.MAX_SEGS]:
        if not _in_fs_roots(p):
            break
        levels.append(p)
    g = git_root(cwd)
    main = _worktree_main(g) if g else None
    if main is not None and main.resolve() not in levels and _in_fs_roots(main.resolve()):
        levels.append(main.resolve())
    for d in levels:
        dirs = [x for x in (d / ".claude", d) if x == d or x.resolve() == d / ".claude"]         # .claude must not be a link leading elsewhere
        if _has_status(dirs):
            return dirs
    return [base / ".claude", base]


def _allowed(real, roots):
    """Inside the session folder / git root, or a file the file viewer would serve (inside an [fs] root, not secret, not an app folder)."""
    for r in roots:
        try:
            real.relative_to(r)
            return True
        except ValueError:
            continue
    try:
        fsroots.check_real(str(real))
        return True
    except fsroots.FsError:
        return False


def candidates(cwd):
    """STATUS*.md files of the convention, newest first: [{"path", "name", "mtime", "size"}]."""
    out = []
    if not cwd or not os.path.isdir(cwd):
        return out
    roots = session_roots(cwd)
    for d in plan_dirs(cwd):
        try:
            for f in d.glob("STATUS*.md"):
                real = f.resolve()
                if real.is_file() and _is_status(real) and _allowed(real, roots):     # a link leading out of the allowed folders is not listed
                    st = real.stat()
                    out.append({"path": str(real), "name": f.name, "mtime": int(st.st_mtime), "size": st.st_size})
        except OSError:
            continue
    out.sort(key=lambda r: -r["mtime"])
    return out


def load_file(cwd):
    """(file info, parsed) of the newest candidate; (None, None) when the session has none. Raises ChecklistError."""
    cands = candidates(cwd)
    if not cands:
        return None, None
    real = Path(cands[0]["path"])
    if cands[0]["size"] > MAX_BYTES:
        raise ChecklistError("the file is too big (%d bytes, limit %d): %s" % (cands[0]["size"], MAX_BYTES, real.name))
    try:
        with open(real, "rb") as f:
            text = f.read(MAX_BYTES + 1).decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise ChecklistError("cannot read %s: %s" % (real.name, e.__class__.__name__))
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ChecklistError("the file is too big (limit %d bytes): %s" % (MAX_BYTES, real.name))
    st = real.stat()
    return {"path": str(real), "name": real.name, "mtime": int(st.st_mtime), "size": st.st_size, "source": "convention"}, parse_markdown(text)


# ---------------------------------------------------------------- todos

def latest_todos(path):
    """Todos of the LAST TodoWrite call of a transcript: ([{"content", "status", "activeForm"}], ts) or ([], None). Only the last TODO_TAIL bytes."""
    if not path:
        return [], None
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if size > TODO_TAIL:
            f.seek(size - TODO_TAIL)
            f.readline()                                        # drop the cut line
        data = f.read()
    best, ts = None, None
    for line in data.splitlines():
        if b'"TodoWrite"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        content = (rec.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "tool_use" and blk.get("name") == "TodoWrite":
                todos = (blk.get("input") or {}).get("todos")
                if isinstance(todos, list):
                    best, ts = todos, rec.get("timestamp")
    out = []
    for t in best or []:
        if isinstance(t, dict) and t.get("content"):
            status = t.get("status") if t.get("status") in ("pending", "in_progress", "completed") else "pending"
            out.append({"content": str(t["content"])[:2000], "status": status, "activeForm": str(t.get("activeForm") or "")[:2000]})
    return out[:500], ts


def build(cwd, transcript):
    """The answer of GET /checklist/<id>. Problems go to file_error / todos_error; the other half is still returned."""
    out = {"file": None, "file_error": None, "title": "", "counts": {k: 0 for k in STATES}, "sections": [], "todos": [], "todos_ts": None,
           "todos_error": None, "cwd": cwd}
    try:
        info, parsed = load_file(cwd)
        if info:
            out.update(file=info, title=parsed["title"], counts=parsed["counts"], sections=parsed["sections"])
    except ChecklistError as e:
        out["file_error"] = str(e)
    except OSError as e:
        out["file_error"] = "cannot read the plan file: %s" % e.__class__.__name__
    try:
        out["todos"], out["todos_ts"] = latest_todos(transcript)
    except OSError as e:
        out["todos_error"] = "cannot read the transcript: %s" % e.__class__.__name__
    return out
