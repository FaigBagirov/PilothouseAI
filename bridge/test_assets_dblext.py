"""Multi-dot file names are captured whole by assets.file_paths (no truncated "a.ru" duplicate of "a.ru.md").

Run: python bridge/test_assets_dblext.py <temp dir>   (pure function; the temp dir is not written)

Method: boundary values of the file-name end: a multi-dot name, a name followed by a sentence dot, a comma, a closing bracket, a quote,
a markdown link and a file:/// link; each case states the one expected result. No numeric threshold.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import assets  # noqa: E402

LONG = "D:\\work\\reports\\2026-01-01_golden_multi\\owner_summary.ru.md"
CASES = [
    ("see D:\\x\\a.ru.md now", ["D:\\x\\a.ru.md"]),
    (LONG, [LONG]),
    ("Report: " + LONG + ".", [LONG]),
    ("pack D:\\x\\x.tar.gz, ok", ["D:\\x\\x.tar.gz"]),
    ("open D:\\x\\report.v2.final.html.", ["D:\\x\\report.v2.final.html"]),
    ("see D:\\x\\a.md.", ["D:\\x\\a.md"]),
    ("D:\\x\\a.md.bak and D:\\x\\app.v1.2.exe", ["D:\\x\\a.md.bak", "D:\\x\\app.v1.2.exe"]),
    ("(D:\\x\\a.md)",["D:\\x\\a.md"]),
    ("`D:\\x y\\a.ru.md`", ["D:\\x y\\a.ru.md"]),
    ("[t](D:\\x\\a.ru.md)", ["D:\\x\\a.ru.md"]),
    ("file:///D:/x/a.ru.md", ["file:///D:/x/a.ru.md"]),
]
bad = 0
for text, want in CASES:
    got = assets.file_paths(text)
    if got != want:
        bad += 1
        print("FAIL", repr(text), got, "want", want)
print("FAILED %d" % bad if bad else "OK test_assets_dblext")
sys.exit(1 if bad else 0)
