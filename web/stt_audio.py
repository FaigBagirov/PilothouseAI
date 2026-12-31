"""Convert a recording (webm/opus, mp4, wav, ...) to raw mono 16 kHz float32 for tinyasr-cli.

Run with the venv python that has PyAV: python stt_audio.py <in> <out.f32>. Exit code 1 and one line on stderr for a broken file.
"""
import sys

import av

RATE = 16000
MAX_SECONDS = 600          # guard against a huge decoded stream; the page records far shorter messages


def main(src, dst):
    written = 0
    resampler = av.AudioResampler(format="flt", layout="mono", rate=RATE)
    with av.open(src) as box, open(dst, "wb") as out:
        if not box.streams.audio:
            raise ValueError("no audio stream")

        def emit(frames):
            nonlocal written
            for f in frames:
                data = f.to_ndarray().astype("<f4").tobytes()
                written += len(data) // 4
                if written > MAX_SECONDS * RATE:
                    raise ValueError("recording too long")
                out.write(data)

        for frame in box.decode(audio=0):
            emit(resampler.resample(frame))
        emit(resampler.resample(None))


if __name__ == "__main__":
    try:
        main(sys.argv[1], sys.argv[2])
    except Exception as e:
        print("%s: %s" % (type(e).__name__, e), file=sys.stderr)
        sys.exit(1)
