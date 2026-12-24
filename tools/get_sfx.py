"""Скачивает звуковые эффекты с Freesound (лицензия CC0, найдены через Openverse) в sfx/.
whoosh/ — вжухи на появление фото и перебивок, pop/ — короткий щелчок на карточки и заголовок.
Звук обрезается до 1.2 сек, громкость выравнивается по пику. Запуск: python tools/get_sfx.py
"""

import re
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import FFMPEG, SFX_DIR  # noqa: E402

CDN = "https://cdn.freesound.org/previews/"
SOUNDS = {
    "whoosh": [
        ("Swipe", "60/60007_71257"),
        ("Air", "60/60026_71257"),
        ("Swing", "60/60000_71257"),
        ("Windy", "60/60002_71257"),
        ("Short", "607/607252_887696"),
        ("Soft", "607/607250_887696"),
        ("Reverse", "446/446010_7079899"),
        ("Electro", "19/19307_84709"),
        ("Space", "220/220191_4100837"),
        ("Deep", "427/427823_2247456"),
    ],
    "pop": [
        ("Pop", "401/401542_2331641"),
        ("Click", "570/570459_8258964"),
        ("Bubble", "669/669918_9129912"),
    ],
}


def peak_gain(path: Path) -> float:
    """Сколько дБ добавить, чтобы пик стал −3 дБ."""
    out = subprocess.run([FFMPEG, "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    m = re.search(r"max_volume: (-?[\d.]+) dB", out)
    return -3 - float(m.group(1)) if m else 0


def main():
    tmp, cut = SFX_DIR / "_download.tmp", SFX_DIR / "_cut.wav"
    for kind, items in SOUNDS.items():
        (SFX_DIR / kind).mkdir(parents=True, exist_ok=True)
        for i, (title, path) in enumerate(items, 1):
            out = SFX_DIR / kind / f"{i:02} {title}.mp3"
            if out.exists():
                continue
            print("↓", kind, title, flush=True)
            try:
                urllib.request.urlretrieve(f"{CDN}{path}-hq.mp3", tmp)
                subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "mp3", "-i", str(tmp), "-t", "1.2",
                                "-af", "afade=t=out:st=1.0:d=0.2", str(cut)], check=True)
                subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(cut), "-af",
                                f"volume={peak_gain(cut):.1f}dB", "-ar", "44100", "-ac", "2", "-b:a", "128k", str(out)],
                               check=True)
            except Exception as e:
                print("  не вышло:", e)
    tmp.unlink(missing_ok=True)
    cut.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
