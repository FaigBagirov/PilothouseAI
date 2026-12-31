"""Speech recognition engines of /api/transcribe: the list for the pages and the optional engine that runs on this computer (TinyASR).

TinyASR is optional. Its places come ONLY from the environment (no built-in default path):
  STT_TINYASR_EXE     full path of the tinyasr-cli program (see tinyasr_cli/README.md)
  STT_TINYASR_MODELS  folder with en-ru-uk.tzf, tr-az.tzf and silero_vad.onnx
  STT_LOCAL_PYTHON    a Python with PyAV (pip install av) that converts the recording
  STT_LOCAL_TMP       folder for the temporary audio files (default: a folder in the system temp directory)
Without them the engine is not listed at all. Kept free of FastAPI so tests can import it with fakes.
"""
import asyncio
import contextlib
import json
import os
import re
import stat
import subprocess
import tempfile
import uuid
from pathlib import Path

CLOUD_ENGINE = "cloud"
TINYASR_ENGINE = "tinyasr"
ENGINE_IDS = (CLOUD_ENGINE, TINYASR_ENGINE)

STT_TINYASR_EXE = os.environ.get("STT_TINYASR_EXE", "").strip()
STT_TINYASR_MODELS = os.environ.get("STT_TINYASR_MODELS", "").strip()
STT_LOCAL_PYTHON = os.environ.get("STT_LOCAL_PYTHON", "").strip()           # has PyAV
STT_AUDIO = str(Path(__file__).with_name("stt_audio.py"))
STT_TMP = os.environ.get("STT_LOCAL_TMP", "").strip() or os.path.join(tempfile.gettempdir(), "stt_local")
TINYASR_PACKS = {"ru": "en-ru-uk", "en": "en-ru-uk", "auto": "en-ru-uk", "az": "tr-az"}   # auto: no language detector, Russian is used
TINYASR_LANGUAGES = ["ru", "en", "az"]
VAD_FILE = "silero_vad.onnx"
TINYASR_THREADS = 2
TINYASR_PARALLEL = 2
# Timeouts of one recognition: a safety limit against a hung child process, not a quality criterion. The program recognises a short
# clip in a few seconds; the limit only has to be far above that, and a slow disk may delay the start.
TIMEOUT_CONVERT_S = 60
TIMEOUT_TINYASR_S = 120
TINYASR_MAX_WAIT = 8             # requests allowed to wait for a free slot (each holds its recording in memory); more are refused at once
_slots = asyncio.Semaphore(TINYASR_PARALLEL)
_waiting = 0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@contextlib.asynccontextmanager
async def _slot():
    """One of the TINYASR_PARALLEL recognition slots; at most TINYASR_MAX_WAIT requests wait for one, the next is refused (EngineError, the caller falls back to the cloud)."""
    global _waiting
    if _waiting >= TINYASR_MAX_WAIT:
        raise EngineError("TinyASR is busy, try again in a moment")
    _waiting += 1
    try:
        await _slots.acquire()
    finally:
        _waiting -= 1
    try:
        yield
    finally:
        _slots.release()


def _private_dir(path):
    """Makes the LAST folder of the path owner-only. On POSIX the folder is created with os.mkdir(mode=0o700) and then checked with os.lstat (which does not
    follow links): a symbolic link, a non-folder or a folder of another user is refused (on a shared /tmp another user could pre-create it, or point a link at
    a folder of this user and re-point it later, and read the recordings). Parent folders are created in the usual way. On Windows the per-user temp folder is
    already private."""
    path = Path(path)
    if os.name == "nt":
        path.mkdir(parents=True, exist_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise EngineError("the speech temp folder is a link or not a folder")
    if st.st_uid != os.getuid():
        raise EngineError("the speech temp folder belongs to another user")
    os.chmod(path, 0o700)


def tinyasr_configured():
    """True when the settings name a TinyASR program at all (the engine is then listed, available or not)."""
    return bool(STT_TINYASR_EXE)


def tinyasr_model_file(pack):
    return Path(STT_TINYASR_MODELS) / (pack + ".tzf")


def tinyasr_missing():
    """-> "" when TinyASR can run, else why it cannot (plain English, shown on the page)."""
    if not STT_TINYASR_EXE:
        return "TinyASR is not set up on this computer"
    if not os.path.isfile(STT_TINYASR_EXE):
        return "The recognition program is not installed at the configured place"
    if not STT_TINYASR_MODELS or not all(tinyasr_model_file(p).is_file() for p in set(TINYASR_PACKS.values())) \
            or not (Path(STT_TINYASR_MODELS) / VAD_FILE).is_file():
        return "A model file is missing"
    if not STT_LOCAL_PYTHON or not os.path.isfile(STT_LOCAL_PYTHON):
        return "The Python that converts the recording (STT_LOCAL_PYTHON) is not set"
    return ""


def engines_info(cloud_name=""):
    """The engines this server really has. The cloud engine (the configured gateway models) is always there; TinyASR only when it is configured.
    Cloud models other than the configured ones are not offered: the server does not know that the gateway has them."""
    out = [{"id": CLOUD_ENGINE, "name": "Cloud: %s" % cloud_name if cloud_name else "Cloud", "where": "cloud",
            "note": "The default", "available": True, "why": "", "languages": None}]
    if tinyasr_configured():
        why = tinyasr_missing()
        out.append({"id": TINYASR_ENGINE, "name": "TinyASR", "where": "this computer",
                    "note": "Small model that runs here; if it fails, the cloud answers",
                    "available": not why, "why": why, "languages": list(TINYASR_LANGUAGES)})
    return out


def norm_lang(lang, default="ru"):
    lang = (lang or "").strip().lower()
    if lang != "auto" and not re.fullmatch(r"[a-z]{2,3}(-[a-z]{2,4})?", lang):
        lang = (default or "").strip().lower()
    return lang.split("-")[0] or "auto"


class EngineError(Exception):
    """The message is safe to show: it is written by us, never copied from another program."""


def short_error(e):
    """A reason that is safe to show on the page: no paths, addresses or keys."""
    code = getattr(getattr(e, "response", None), "status_code", None)
    if code:
        return "HTTP %d" % code
    if isinstance(e, EngineError):
        return str(e)[:120]
    name = type(e).__name__
    if "Timeout" in name:
        return "timeout"
    m = re.match(r"HTTP \d{3}", str(e))
    return m.group(0) if m else name


async def _run(argv, timeout):
    """-> (returncode, stdout, stderr) of our own child process; it is killed on timeout or when the request is cancelled."""
    p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, creationflags=_NO_WINDOW)
    try:
        out, err = await asyncio.wait_for(p.communicate(), timeout)
    except BaseException:
        try:
            p.kill()
            await asyncio.wait_for(p.wait(), 10)
        except Exception:
            pass
        raise
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def tinyasr_transcribe(audio_bytes, fmt, language, default_lang="ru", runner=None):
    """-> {"text", "audio_seconds", "run_seconds"}; raises EngineError. At most TINYASR_PARALLEL recognitions run, the rest wait."""
    runner = runner or _run
    why = tinyasr_missing()
    if why:
        raise EngineError("TinyASR is not available: " + why)
    lang = norm_lang(language, default_lang)
    pack = TINYASR_PACKS.get(lang)
    if not pack:
        raise EngineError("TinyASR does not support this language")
    code = "ru" if lang == "auto" else lang      # the library recognises in exactly one language; no detector yet
    ext = re.sub(r"[^a-z0-9]", "", (fmt or "webm").lower()) or "webm"
    job = Path(STT_TMP) / "req" / uuid.uuid4().hex[:12]
    audio, pcm = job.with_suffix("." + ext), job.with_suffix(".f32")
    async with _slot():
        try:
            _private_dir(Path(STT_TMP))
            _private_dir(job.parent)
            audio.write_bytes(audio_bytes)
            try:
                rc, _, err = await runner([STT_LOCAL_PYTHON, "-X", "utf8", STT_AUDIO, str(audio), str(pcm)], TIMEOUT_CONVERT_S)
                if rc != 0:
                    print("tinyasr: convert failed: %s" % err.strip()[-200:], flush=True)
                    raise EngineError("the recording could not be read")
                rc, out, err = await runner([STT_TINYASR_EXE, str(tinyasr_model_file(pack)), str(Path(STT_TINYASR_MODELS) / VAD_FILE),
                                             code, str(pcm), str(TINYASR_THREADS)], TIMEOUT_TINYASR_S)
            except asyncio.TimeoutError:
                raise EngineError("TinyASR took too long")
            if rc != 0:
                print("tinyasr: program failed (%s): %s" % (rc, err.strip()[-200:]), flush=True)
                raise EngineError("the TinyASR program failed")
            try:
                res = json.loads(out.strip().splitlines()[-1])
                return {"text": str(res["text"]), "audio_seconds": float(res["audio_seconds"]), "run_seconds": float(res["run_seconds"])}
            except Exception:
                raise EngineError("bad answer from the TinyASR program")
        finally:
            for f in (audio, pcm):
                try:
                    f.unlink()
                except OSError:
                    pass
