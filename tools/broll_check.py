"""Самопроверка перебивок: собирает 4-секундный ролик в раскладках full/top/card с фото, видео и лого.
Запуск: venv/bin/python tools/broll_check.py"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
from config import FFMPEG  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    T = Path(tmp)
    lavfi = lambda src, out, *extra: editor.run([FFMPEG, "-y", "-f", "lavfi", "-i", src, *extra, str(T / out)])
    lavfi("testsrc2=s=720x1280:d=4", "base.mp4", "-f", "lavfi", "-i", "sine=d=4", "-shortest")
    lavfi("testsrc=s=640x360:d=2", "clip.mp4")  # горизонтальное видео → вписывается целиком поверх размытой копии
    lavfi("color=c=red:s=720x1280", "tall.jpg", "-frames:v", "1")  # вертикальное фото → заполняет кадр
    lavfi("color=c=white:s=300x100", "logo.png", "-frames:v", "1")
    for style in ("full", "top", "card"):
        wd = T / style
        wd.mkdir()
        o = editor.EditOptions(aspect="9:16", photos=True, photo_style=style, cta=True, logo_file=str(T / "logo.png"),
                               photo_files=[[str(T / "clip.mp4"), ""], [str(T / "tall.jpg"), ""]])
        out, notes = editor.process(T / "base.mp4", wd, o)
        dur = editor.get_duration(out)
        assert 6.5 < dur < 7.5, (style, dur)  # 4 сек ролика + 3 сек финального слайда
        print("ok", style, f"{dur:.1f} сек", notes)
