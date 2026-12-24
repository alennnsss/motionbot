"""Скачивает музыку в music/: лоу-фай, хип-хоп, синтвейв, кино. Вся под CC0: можно бесплатно, в рекламе, без указания автора.
Громкость выравнивается (loudnorm), трек обрезается до 90 сек — длиннее Reels не бывает, ffmpeg зациклит.
Запуск: python tools/get_music.py
"""

import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import FFMPEG, MUSIC_DIR  # noqa: E402

FMA = "https://files.freemusicarchive.org/storage-freemusicarchive-org/tracks/"  # HoliznaCC0, freemusicarchive.org/music/holiznacc0
FREEPD = "https://a.ocv.me/pub/stuff/music/freepd/epic/"  # freepd.com закрылся, это его зеркало
# (название на кнопке — по нему ИИ понимает настроение, ссылка, сколько секунд тихого вступления пропустить)
TRACKS = [
    ("Lo-fi Warm", FMA + "2hFTiuqYI7onbLzpi9ldoBP8AYeuStsCUxTqm6vd.mp3", 0),  # Roof Tops
    ("Lo-fi Dreamy", FMA + "je7RethXWuduCoRV6Gq3w25yDXvxYnnOWt5OGlgv.mp3", 0),  # Lucid
    ("Lo-fi Soft", FMA + "CbNZO1QUuJq1f50RHzZ5kykNj1hdqT04UaWOYSNf.mp3", 0),  # Moon Unit
    ("Lo-fi City", FMA + "eBslofVZ8bIRqxjGjy3HJcclP5CZriMx1iv5yCAB.mp3", 3),  # Lost In The City
    ("Lo-fi Sunset", FMA + "xY61Jdd0qLKdI8245OtZQc7XOxTgJo2zn2tY8vW6.mp3", 0),  # August Never Lasts
    ("Hip-Hop Calm", FMA + "rQUa9zEiYVzSGC3IQlvdYEmszMWrKGkeQ7ou0nP6.mp3", 0),  # Timelines
    ("Hip-Hop Street", FMA + "S2PVQAXdmcYCDUFXEtqPwfIX9XBAkhwiQGcKK6uj.mp3", 6),  # Fresh Fit
    ("Hip-Hop Laid Back", FMA + "LAgVpVHq5zNtFfoGRuekcRZSz9kkCpgxRjRsOqqt.mp3", 10),  # Unwind
    ("Hip-Hop Business", FMA + "u8bPQtcGMxlELVdu3Z44EBzVTB3rxJ9LJO9b71Os.mp3", 0),  # Studio Apartment
    ("Hip-Hop Vlog", FMA + "8mlLtuhQCO7ohFxygnQb39fJBNNxM2iTjr6Bdrff.mp3", 10),  # Day Trips
    ("Dark Trap", FMA + "91zT2eS5mOUpUgqyOcEmxruDr0A8kWM5WUlpF8n6.mp3", 6),  # Skill Test
    ("Phonk", FMA + "QO9oU2v7nw6P5fgYRO5ORPKLnygxqRHyqs9cKXPK.mp3", 2),  # Phonk Remix
    ("Synthwave Night", FMA + "yYvl1UOJqmrvHNetZJWEu6TOkQPLZwqszdca7fGf.mp3", 0),  # Night Life
    ("Synthwave Drive", FMA + "aMnXXiVF5hW9DxadJ8xUOsEccZjO1UAlJDl9BjOP.mp3", 6),  # Cyber Anxiety
    ("Electronic Drive", FMA + "4rHAGwpxfZXDye4JNMh9EQs6MsDoQgPyCrxC4pzR.mp3", 1),  # Make Money
    ("Modern Funk", FMA + "gvipQswrNI4uF5PNymw5d1cWq9gqqdTIsgHDMKCJ.mp3", 0),  # Make Funk
    ("Energetic Beat", FMA + "drE9EuSyUbnMnhnrD7K0Pivsdsv4knYjQ2CpV7aX.mp3", 0),  # Movement
    ("Motivation", FMA + "qNS9DUjC3V3CVWw7cOTXUsIclwOln6NZIq9OlsGE.mp3", 12),  # Never Giving Up
    ("Suspense Story", FMA + "Tvb0DDm30Pc0zqEJB3UAJscCXysMFzWj5iZn81Um.mp3", 0),  # Dangerous Voyage
    ("Calm Piano", FMA + "uGFgbWaUKc0LLRnbLShVKZ7yhiK5nsxczsKgpcvW.mp3", 0),  # Drifting Piano
    ("Ambient Calm", FMA + "Ezl0hehTpT9uZOQSob72CXcbH1TSnfCpUG0khDQG.mp3", 0),  # Cosmic Waves
    ("Cinematic Emotional", FREEPD + "Emotional%20Blockbuster%202.mp3", 0),
    ("Cinematic Epic", FREEPD + "Epic%20Blockbuster%202.mp3", 0),
]


def main():
    MUSIC_DIR.mkdir(exist_ok=True)
    tmp = MUSIC_DIR / "_download.tmp"
    for i, (title, url, skip) in enumerate(TRACKS, 1):
        out = MUSIC_DIR / f"{i:02} {title}.mp3"
        if out.exists():
            continue
        print("↓", title, flush=True)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            tmp.write_bytes(urllib.request.urlopen(req, timeout=120).read())
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-ss", str(skip), "-f", "mp3", "-i", str(tmp), "-t", "90",
                            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,afade=t=out:st=88:d=2",
                            "-ar", "44100", "-ac", "2", "-b:a", "128k", str(out)], check=True)
        except Exception as e:
            print("  не вышло:", e)
    tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
