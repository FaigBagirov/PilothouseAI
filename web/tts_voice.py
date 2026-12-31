"""Read-aloud voice choice: the allowed Silero voices and speeds, request validation and the audio cache key.
Kept in its own module so a unit test can import it without starting the web server."""
import hashlib

VOICES = ["aidar", "eugene", "baya", "kseniya", "xenia"]     # the speakers of the Silero v5 Russian model; aidar, eugene: male, the rest: female
DEFAULT_VOICE = "baya"
SPEED_MIN, SPEED_MAX, SPEED_STEP = 0.8, 1.5, 0.1     # SPEED_STEP is the step of the page slider; the server accepts any value in range and rounds it to 0.1
DEFAULT_SPEED = 1.0


def validate(voice, speed):
    """-> (voice, speed, error). Missing values (None / "") fall back to the defaults; anything else must be allowed, else error is a clear text (HTTP 400)."""
    if voice is None or voice == "":
        voice = DEFAULT_VOICE
    if not isinstance(voice, str) or voice not in VOICES:
        return None, None, "unknown voice %r; allowed: %s" % (voice, ", ".join(VOICES))
    if speed is None or speed == "":
        speed = DEFAULT_SPEED
    if isinstance(speed, bool):
        return None, None, "speed must be a number between %s and %s" % (SPEED_MIN, SPEED_MAX)
    try:
        sp = float(speed)
    except (TypeError, ValueError):
        return None, None, "speed must be a number between %s and %s" % (SPEED_MIN, SPEED_MAX)
    if sp != sp or not (SPEED_MIN - 1e-9 <= sp <= SPEED_MAX + 1e-9):
        return None, None, "speed %s is out of range %s..%s" % (speed, SPEED_MIN, SPEED_MAX)
    return voice, round(sp, 1), None


def cache_key(voice, speed, spoken):
    """Key of one cached audio file: voice and speed are part of it, so the cache never mixes voices."""
    return hashlib.sha256(("%s|%.1f|%s" % (voice, float(speed), spoken)).encode("utf-8")).hexdigest()[:32]
