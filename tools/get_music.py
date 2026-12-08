"""Скачивает музыку FreePD (CC0: можно бесплатно, в рекламе, без указания автора) в music/.
Громкость выравнивается (loudnorm), трек обрезается до 90 сек — длиннее Reels не бывает, ffmpeg зациклит.
Запуск: python tools/get_music.py
"""

import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import FFMPEG, MUSIC_DIR  # noqa: E402

MIRROR = "https://a.ocv.me/pub/stuff/music/freepd/"  # freepd.com закрылся, это его зеркало
# (название на кнопке, папка, файл)
TRACKS = [
    ("Lo-fi Boogie", "chill", "Downtown Boogie"),
    ("Energy Pop", "chill", "Energizing"),
    ("Chill Trance", "chill", "Blippy Trance"),
    ("Sunny Chill", "chill", "Wisdom in the Sun"),
    ("Calm", "chill", "Infinite Peace"),
    ("Beat", "electronic", "Beat One"),
    ("Deep Beat", "electronic", "Hear What They Say"),
    ("Drums", "electronic", "Backbeat"),
    ("Lofi Beat", "electronic", "Meditating Beat"),
    ("Funk", "jazz", "Funkeriffic"),
    ("Groove", "jazz", "Groovin"),
    ("Lounge", "jazz", "Martini Sunset"),
    ("Funky Energy", "scoring", "Funky Energy Loop"),
    ("Vlog", "scoring", "Slice of Life"),
    ("Travel", "scoring", "Travelers Notebook"),
    ("Action", "scoring", "Action Strike"),
    ("Emotional", "epic", "Emotional Blockbuster 2"),
    ("Epic", "epic", "Epic Blockbuster 2"),
    ("Hero", "epic", "Heroic Adventure"),
    ("Funny", "comedy", "Silly Boy"),
    ("Quirky", "comedy", "Llama in Pajama"),
    ("Piano", "romantic", "Lovely Piano Song"),
    ("Nostalgia", "romantic", "Nostalgic Piano"),
    ("Reggae", "unsorted", "Sunny Rasta"),
]


def main():
    MUSIC_DIR.mkdir(exist_ok=True)
    tmp = MUSIC_DIR / "_download.tmp"
    for i, (title, folder, name) in enumerate(TRACKS, 1):
        out = MUSIC_DIR / f"{i:02} {title}.mp3"
        if out.exists():
            continue
        url = MIRROR + folder + "/" + urllib.parse.quote(name) + ".mp3"
        print("↓", title, flush=True)
        try:
            urllib.request.urlretrieve(url, tmp)
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "mp3", "-i", str(tmp), "-t", "90",
                            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=out:st=88:d=2",
                            "-ar", "44100", "-ac", "2", "-b:a", "128k", str(out)], check=True)
        except Exception as e:
            print("  не вышло:", e)
    tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
