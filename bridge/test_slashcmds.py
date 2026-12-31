"""Checks for slashcmds.py: the slash-command list the Claude page offers for one session.

Run: python bridge/test_slashcmds.py <empty temp dir>   (SYNTHETIC command / skill files inside the temp dir only)

Method: equivalence classes of a command's origin (project command, nested project command, project skill, user command, built-in,
plugin name from the process list), each with its expected source / kind / description; front-matter variants (plain, folded ">",
quoted, missing); negative controls: names starting with "_" and names with spaces are dropped. Basis: the contract in the slashcmds.py
docstring and the Claude Code command / skill file layout (.claude/commands/**/*.md, .claude/skills/<name>/SKILL.md).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import slashcmds as sc  # noqa: E402

if len(sys.argv) < 2:
    sys.exit("usage: test_slashcmds.py <temp dir>")
root = sys.argv[1]
import shutil  # noqa: E402
shutil.rmtree(root, ignore_errors=True)
os.makedirs(os.path.join(root, "proj", ".claude", "commands", "sub"), exist_ok=True)
os.makedirs(os.path.join(root, "proj", ".claude", "skills", "myskill"), exist_ok=True)
os.makedirs(os.path.join(root, "home", "commands"), exist_ok=True)
open(os.path.join(root, "proj", ".claude", "commands", "ping.md"), "w", encoding="utf-8").write("---\ndescription: Say pong\n---\nPONG $ARGUMENTS\n")
open(os.path.join(root, "proj", ".claude", "commands", "sub", "deep.md"), "w", encoding="utf-8").write("no front matter\n")
open(os.path.join(root, "proj", ".claude", "skills", "myskill", "SKILL.md"), "w", encoding="utf-8").write("---\nname: myskill\ndescription: >\n  Does a thing\n  over two lines\n---\nbody\n")
open(os.path.join(root, "home", "commands", "mine.md"), "w", encoding="utf-8").write("---\ndescription: 'User one'\n---\nx\n")

r = sc.listing(None, os.path.join(root, "proj"), os.path.join(root, "home"))
by = {c["name"]: c for c in r["commands"]}
assert not r["live"]
assert by["ping"]["desc"] == "Say pong" and by["ping"]["source"] == "project" and by["ping"]["kind"] == "send"
assert "sub:deep" in by and by["sub:deep"]["desc"] == ""
assert by["myskill"]["source"] == "project skill" and by["myskill"]["desc"].startswith("Does a thing")
assert by["mine"]["desc"] == "User one" and by["mine"]["source"] == "user"
assert by["compact"]["kind"] == "send" and by["model"]["ui"] == "model" and by["vim"]["kind"] == "na" and "not available" in by["vim"]["hint"]
# the process' own list wins; names that only a plugin/skill gives are plain "send"
r = sc.listing(["ping", "compact", "plug:thing", "__hidden", "bad name"], os.path.join(root, "proj"), os.path.join(root, "home"))
by = {c["name"]: c for c in r["commands"]}
assert r["live"] and "plug:thing" in by and by["plug:thing"]["source"] == "plugin" and "__hidden" not in by and "bad name" not in by
assert [c["name"] for c in r["commands"]][0] == "ping"          # project commands first
print("slashcmds ok")
