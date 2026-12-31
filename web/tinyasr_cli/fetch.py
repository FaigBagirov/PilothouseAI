"""Fetch the TinyASR library sources (pinned commit) and the models, then check their SHA-256.

  python fetch.py            download what is missing and verify
  python fetch.py --pin      write sources.sha256 / models.sha256 from what was downloaded (only when moving the pin)
Sources go to tinyasr-src/ and models to models/ next to this file (both ignored by git); other places: --src-dir, --model-dir.
"""
import gzip
import hashlib
import sys
import urllib.request
from pathlib import Path

COMMIT = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
CODE_URL = "https://raw.githubusercontent.com/dkaraush/tinyasr/%s/" % COMMIT
MODEL_REVISION = "0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239"
MODEL_URL = "https://huggingface.co/TelegramMessenger/TinyASR/resolve/%s/" % MODEL_REVISION
MODELS = ["en-ru-uk.tzf.gz", "tr-az.tzf.gz", "silero_vad.onnx.gz"]
SOURCES = ["Cargo.toml", "LICENSE", "README.md", "include/tinyasr.h", "include/tinylid.h"] + ["src/" + n for n in (
    "compat.rs context.rs fbank.rs ffi.rs file.rs kernels.rs lib.rs lid/ffi.rs lid/gemm.rs lid/mod.rs model.rs "
    "no_std_runtime.rs onnx.rs par.rs pool.rs session.rs text.rs tinypar.rs vad.rs zapformer.rs").split()]
HERE = Path(__file__).resolve().parent
SRC_DIR = HERE / "tinyasr-src"
MODEL_DIR = HERE / "models"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def get(url, path):
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with urllib.request.urlopen(url, timeout=120) as r:
        part.write_bytes(r.read())
    part.replace(path)
    print("got", path)


def check(list_file, root, names, pin):
    got = {n: sha(root / n) for n in names}
    if pin:
        list_file.write_text("".join("%s  %s\n" % (got[n], n) for n in names), encoding="utf-8", newline="\n")
        return True
    want = dict(reversed(line.split("  ", 1)) for line in list_file.read_text(encoding="utf-8").splitlines() if line)
    bad = [n for n in names if want.get(n) != got[n]]
    for n in bad:
        print("SHA-256 MISMATCH:", root / n)
    return not bad


def main():
    global SRC_DIR, MODEL_DIR
    args = sys.argv[1:]
    for flag in ("--src-dir", "--model-dir"):
        if flag in args:
            i = args.index(flag)
            path = Path(args[i + 1]).resolve()
            if flag == "--src-dir":
                SRC_DIR = path
            else:
                MODEL_DIR = path
    pin = "--pin" in args
    for n in SOURCES:
        get(CODE_URL + n, SRC_DIR / n)
    for n in MODELS:
        get(MODEL_URL + "models/" + n, MODEL_DIR / n)
    ok = check(HERE / "sources.sha256", SRC_DIR, SOURCES, pin)
    ok = check(HERE / "models.sha256", MODEL_DIR, MODELS, pin) and ok
    if not ok:
        return 1
    for n in MODELS:                          # the library reads uncompressed files
        out = MODEL_DIR / n[:-3]
        data = gzip.decompress((MODEL_DIR / n).read_bytes())
        if not out.is_file() or out.read_bytes() != data:
            out.write_bytes(data)
    names = [n[:-3] for n in MODELS] + MODELS + (["tinyasr-cli.exe"] if (MODEL_DIR / "tinyasr-cli.exe").is_file() else [])
    (MODEL_DIR / "SHA256SUMS.txt").write_text("".join("%s  %s\n" % (sha(MODEL_DIR / n), n) for n in names), encoding="utf-8", newline="\n")
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
