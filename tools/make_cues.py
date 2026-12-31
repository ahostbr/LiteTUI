"""Writes the two recording cues, assets/rec-start.wav (rising) and rec-stop.wav (falling).

Run from the project folder: python tools/make_cues.py. Nothing but the standard library.
"""
import math
import struct
import wave
from pathlib import Path

RATE = 22050
TONE_S = 0.08
FADE_S = 0.01
LOUD = 0.35
ASSETS = Path(__file__).resolve().parents[1] / "src" / "litetui" / "assets"


def tone(hz: float) -> list[int]:
    n, fade = int(RATE * TONE_S), int(RATE * FADE_S)
    return [int(32767 * LOUD * min(1.0, i / fade, (n - i) / fade) * math.sin(2 * math.pi * hz * i / RATE))
            for i in range(n)]


def write(name: str, notes: tuple[float, ...]) -> None:
    samples = [s for hz in notes for s in tone(hz)]
    with wave.open(str(ASSETS / name), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(struct.pack(f"<{len(samples)}h", *samples))


if __name__ == "__main__":
    write("rec-start.wav", (660.0, 880.0))
    write("rec-stop.wav", (880.0, 660.0))
