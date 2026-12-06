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

    # вперемешку: за человеком (маска), на весь экран, карточка, сверху (видео) + вжух на каждое появление
    wd = T / "mix"
    wd.mkdir()
    o = editor.EditOptions(aspect="9:16", photos=True, photo_mode="mix", sfx=True,
                           photo_files=[[str(T / "tall.jpg"), ""]] * 3 + [[str(T / "clip.mp4"), ""]])
    out, notes = editor.process(T / "base.mp4", wd, o)
    assert "🖼 Фото: 4 шт. (за человеком, на весь экран, карточкой, сверху)" in notes, notes
    assert "🔊 Звуковые эффекты: 4" in notes, notes
    print("ok mix", notes)

    # план ИИ без Ollama и интернета: подменяем речь, ответ ИИ и поиск фото
    editor._cached_words = lambda *a: [[0.2, 0.6, " Дом"], [0.7, 1.4, " в горах."], [2.0, 2.6, " С 1947"], [2.7, 3.5, " года."]]
    editor.ai.available = lambda: True
    editor.ai.edit_plan = lambda sents, frames=None: frames and {"broll": [[0, "full", "house"]], "cards": [[1, "с 1947 года"]]}
    editor.photo_search.search_photos = lambda q, n, dest, k, check=None: [T / "tall.jpg"]
    wd = T / "plan"
    wd.mkdir()
    out, notes = editor.process(T / "base.mp4", wd, editor.EditOptions(aspect="9:16", subtitles=True, ai_plan=True))
    assert "🎬 План ИИ: перебивок 1, карточек 1" in notes, notes
    assert "Plate" in (wd / "subs.ass").read_text(encoding="utf-8")
    red = editor.run([FFMPEG, "-v", "error", "-ss", "1", "-i", str(out), "-frames:v", "1", "-vf", "crop=8:8:0:0",
                      "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])  # на 1-й секунде — красная перебивка на весь экран
    r, g, b = (ord(c) for c in red.stdout[:3])
    assert r > 180 and g < 80 and b < 80, (r, g, b)
    print("ok plan", notes)
