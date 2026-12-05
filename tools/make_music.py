"""Генерирует 10 фоновых треков для бота (свои, без авторских прав).

Запуск: python tools/make_music.py  → файлы появятся в папке music/
Нужны numpy и ffmpeg.
"""

import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 44100
OUT = Path(__file__).resolve().parent.parent / "music"
rng = np.random.default_rng(7)

NOTE = {"C": 0, "C#": 1, "D": 2, "D#": 3, "E": 4, "F": 5, "F#": 6, "G": 7, "G#": 8, "A": 9, "A#": 10, "B": 11}
MAJOR = [0, 2, 4, 5, 7, 9, 11]
MINOR = [0, 2, 3, 5, 7, 8, 10]


def freq(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def env(n: int, attack=0.005, decay=0.3) -> np.ndarray:
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * np.exp(-t / decay)


def lowpass_fast(x: np.ndarray, cutoff: float) -> np.ndarray:
    # то же через свёртку с экспонентой (быстро)
    a = np.exp(-2 * np.pi * cutoff / SR)
    k = (1 - a) * a ** np.arange(int(SR * 0.02))
    return np.convolve(x, k)[: len(x)]


# ---------- инструменты ----------

def kick(n):
    t = np.arange(n) / SR
    f = 45 + 90 * np.exp(-t * 30)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 7)


def snare(n):
    t = np.arange(n) / SR
    noise = rng.uniform(-1, 1, n) * np.exp(-t * 18)
    tone = np.sin(2 * np.pi * 190 * t) * np.exp(-t * 25)
    return 0.6 * noise + 0.4 * tone


def hat(n):
    t = np.arange(n) / SR
    noise = np.diff(rng.uniform(-1, 1, n + 1))
    return noise * np.exp(-t * 60) * 0.5


def clap(n):
    t = np.arange(n) / SR
    noise = rng.uniform(-1, 1, n)
    e = np.exp(-t * 30) + 0.6 * np.exp(-np.maximum(t - 0.012, 0) * 30) * (t > 0.012)
    return lowpass_fast(noise * e, 3000) * 1.5


def pluck(f, n, bright=0.5):
    # Karplus-Strong: звучит как гитара/арфа
    period = max(int(SR / f), 2)
    buf = rng.uniform(-1, 1, period)
    out = np.empty(n)
    for i in range(n):
        out[i] = buf[i % period]
        buf[i % period] = 0.996 * (bright * buf[i % period] + (1 - bright) * buf[(i + 1) % period])
    return out


def keys(f, n, decay=0.8):
    t = np.arange(n) / SR
    tone = sum(np.sin(2 * np.pi * f * h * t) / h ** 1.5 for h in (1, 2, 3, 4))
    return tone * env(n, 0.005, decay)


def pad(freqs, n):
    t = np.arange(n) / SR
    x = np.zeros(n)
    for f in freqs:
        for det in (-0.12, 0, 0.12):
            ph = 2 * np.pi * f * (1 + det / 100) * t
            x += 2 * (ph / (2 * np.pi) % 1) - 1  # пила
    x = lowpass_fast(x / (3 * len(freqs)), 900)
    a = np.clip(t / 0.4, 0, 1) * np.clip((t[-1] - t) / 0.3, 0, 1)
    return x * a


def bass(f, n, kind="sine"):
    t = np.arange(n) / SR
    if kind == "saw":
        x = lowpass_fast(2 * (f * t % 1) - 1, 400)
    else:
        x = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t)
    return x * env(n, 0.01, 0.6) * np.clip((t[-1] - t) / 0.02, 0, 1)


# ---------- сборка трека ----------

def place(track, sound, pos):
    end = min(len(track), pos + len(sound))
    track[pos:end] += sound[: end - pos]


def chord(root_midi, scale, degree, size=3):
    notes = []
    for k in range(size):
        d = degree + 2 * k
        notes.append(root_midi + scale[d % 7] + 12 * (d // 7))
    return notes


def make_track(s: dict) -> np.ndarray:
    bpm, bars = s["bpm"], s.get("bars", 16)
    step = int(SR * 60 / bpm / 4)  # 16-я нота
    bar = step * 16
    n = bar * bars
    scale = MINOR if s["minor"] else MAJOR
    root = 48 + NOTE[s["key"]]
    drums, music, low = np.zeros(n), np.zeros(n), np.zeros(n)
    pat = s["drums"]

    for b in range(bars):
        degree = s["prog"][b % len(s["prog"])]
        notes = chord(root + 12, scale, degree, 4 if s.get("seventh") else 3)
        start = b * bar
        intro = b < 2 and s.get("intro", True)
        swing = s.get("swing", 0)

        # барабаны
        if not intro or s.get("drums_from_start"):
            for i in range(16):
                pos = start + i * step + (int(step * swing) if i % 2 else 0)
                if pat.get("k") and pat["k"][i] == "x":
                    place(drums, kick(int(SR * 0.4)) * 1.0, pos)
                if pat.get("s") and pat["s"][i] == "x":
                    place(drums, (clap if s.get("clap") else snare)(int(SR * 0.3)) * 0.55, pos)
                if pat.get("h") and pat["h"][i] == "x":
                    place(drums, hat(int(SR * 0.08)) * (0.35 if i % 4 == 0 else 0.25), pos)

        # аккорды
        if s.get("pad"):
            place(music, pad([freq(m) for m in notes], bar) * 0.5, start)
        if s.get("keys"):
            for i in s.get("keys_hits", [0, 6, 10]):
                for m in notes:
                    place(music, keys(freq(m), step * 6, s.get("keys_decay", 0.8)) * 0.12, start + i * step)

        # арпеджио / мелодия
        if s.get("arp") and not (intro and s.get("arp_late")):
            seq = s["arp"]
            for i, idx in enumerate(seq):
                if idx is None:
                    continue
                m = notes[idx % len(notes)] + 12 * (idx // len(notes)) + s.get("arp_oct", 0)
                place(music, pluck(freq(m), step * 4, s.get("bright", 0.5)) * 0.35, start + i * step * 16 // len(seq))

        # бас
        if s.get("bass"):
            bass_root = root - 12 + scale[degree % 7]
            for i in s.get("bass_hits", [0, 8]):
                place(low, bass(freq(bass_root), step * 4, s.get("bass_kind", "sine")) * 0.5, start + i * step)

    mix = drums * s.get("drum_gain", 1.0) + music + low
    if s.get("lofi"):
        mix = lowpass_fast(mix, 3500)
        crackle = (rng.random(n) > 0.9995) * rng.uniform(-0.3, 0.3, n)
        mix += crackle + rng.normal(0, 0.004, n)

    # нормализация
    fade = int(SR * 0.01)  # без долгих затуханий: трек зацикливается, затухание делает бот
    mix[:fade] *= np.linspace(0, 1, fade)
    mix[-fade:] *= np.linspace(1, 0, fade)
    mix = np.tanh(mix / (np.max(np.abs(mix)) + 1e-9) * 1.2)
    return mix / np.max(np.abs(mix)) * 0.9


FOUR = "x...x...x...x..."
BACK = "....x.......x..."
HATS8 = "x.x.x.x.x.x.x.x."
HATS16 = "xxxxxxxxxxxxxxxx"
OFFH = "..x...x...x...x."

TRACKS = [
    ("01 Lo-fi Chill", dict(bpm=78, key="D", minor=False, prog=[1, 4, 0, 5], seventh=True, keys=True, keys_decay=1.2,
                            drums=dict(k="x......x..x.....", s=BACK, h=HATS8), swing=0.18, bass=True, lofi=True)),
    ("02 Happy Ukulele", dict(bpm=112, key="C", minor=False, prog=[0, 4, 5, 3], arp=[0, 1, 2, 1, 0, 1, 2, 1],
                              bright=0.6, drums=dict(k="x.......x.......", s=BACK, h=OFFH), clap=True, bass=True,
                              bass_hits=[0, 6, 8])),
    ("03 Upbeat Pop", dict(bpm=120, key="G", minor=False, prog=[0, 4, 5, 3], pad=True, arp=[0, 1, 2, 3, 2, 1, 0, 1],
                           arp_oct=12, drums=dict(k=FOUR, s=BACK, h=OFFH), clap=True, bass=True, bass_kind="saw",
                           bass_hits=[0, 3, 6, 8, 11, 14])),
    ("04 Corporate Inspire", dict(bpm=104, key="E", minor=False, prog=[0, 5, 3, 4], pad=True,
                                  arp=[0, 1, 2, 1] * 4, bright=0.55, drums=dict(k="x.......x.......", s=BACK, h=HATS8),
                                  bass=True)),
    ("05 Hip-Hop Beat", dict(bpm=90, key="A", minor=True, prog=[0, 5, 3, 4], keys=True, keys_hits=[0, 10],
                             drums=dict(k="x.....x...x.....", s=BACK, h=HATS16), swing=0.1, bass=True,
                             bass_hits=[0, 6, 10], drum_gain=1.2)),
    ("06 Energetic EDM", dict(bpm=128, key="F", minor=True, prog=[0, 5, 2, 6], pad=True, arp=[0, 1, 2, 3] * 4,
                              arp_oct=12, bright=0.7, drums=dict(k=FOUR, s=BACK, h=OFFH), clap=True, bass=True,
                              bass_kind="saw", bass_hits=[2, 6, 10, 14])),
    ("07 Calm Ambient", dict(bpm=70, key="C", minor=False, prog=[0, 3, 5, 4], pad=True, seventh=True,
                             arp=[0, None, 2, None, 1, None, 3, None], arp_oct=12, bright=0.3,
                             drums=dict(), intro=False)),
    ("08 Dramatic Story", dict(bpm=84, key="D", minor=True, prog=[0, 5, 2, 6], pad=True, keys=True,
                               keys_hits=[0], keys_decay=2.0, drums=dict(k="x.......x.......", s="............x..."),
                               bass=True, bass_hits=[0])),
    ("09 Funny Bounce", dict(bpm=124, key="A#", minor=False, prog=[0, 3, 4, 0], arp=[0, None, 2, None] * 2,
                             bright=0.4, drums=dict(k="x...x...x...x...", s=BACK, h=OFFH), bass=True,
                             bass_hits=[0, 4, 8, 12])),
    ("10 Travel Vlog", dict(bpm=100, key="E", minor=False, prog=[0, 4, 5, 3], keys=True, keys_hits=[0, 3, 6, 10, 12],
                            keys_decay=0.5, arp=[2, 1, 0, 1] * 2, arp_oct=12, bright=0.55,
                            drums=dict(k="x.....x.x.......", s=BACK, h=HATS8), clap=True, bass=True,
                            bass_hits=[0, 6, 8])),
]


def save_mp3(x: np.ndarray, path: Path):
    stereo = np.stack([x, np.roll(x, int(SR * 0.012)) * 0.95], axis=1)  # лёгкая ширина стерео
    pcm = (stereo * 32767).astype("<i2").tobytes()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-b:a", "160k", str(path)], input=pcm, check=True)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    only = sys.argv[1:]
    for name, spec in TRACKS:
        if only and not any(o in name for o in only):
            continue
        save_mp3(make_track(spec), OUT / f"{name}.mp3")
        print("✓", name)
