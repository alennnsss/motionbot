"""Самопроверка перебивок: собирает 4-секундный ролик в раскладках full/top/card с фото, видео и лого.
Запуск: venv/bin/python tools/broll_check.py"""

import subprocess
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
    editor.ai.available = lambda: False  # тут проверяем раскладки фото: текст слайда от ИИ запускал бы распознавание писка вместо речи
    for style in ("full", "top", "card"):
        wd = T / style
        wd.mkdir()
        o = editor.EditOptions(aspect="9:16", photos=True, photo_style=style, cta=True, logo_file=str(T / "logo.png"),
                               photo_files=[[str(T / "clip.mp4"), ""], [str(T / "tall.jpg"), ""]])
        out, notes = editor.process(T / "base.mp4", wd, o)
        dur = editor.get_duration(out)
        assert 6.5 < dur < 7.5, (style, dur)  # 4 сек ролика + 3 сек финального слайда
        print("ok", style, f"{dur:.1f} сек", notes)

    # вперемешку: за человеком (маска), на весь экран, карточка, сверху (видео) + вжух не чаще раза в 5 секунд
    wd = T / "mix"
    wd.mkdir()
    o = editor.EditOptions(aspect="9:16", photos=True, photo_mode="mix", sfx=True,
                           photo_files=[[str(T / "tall.jpg"), ""]] * 3 + [[str(T / "clip.mp4"), ""]])
    out, notes = editor.process(T / "base.mp4", wd, o)
    assert "🖼 Фото: 4 шт. (за человеком, на весь экран, карточкой, сверху)" in notes, notes
    assert "🔊 Звуковые эффекты: 1" in notes, notes
    print("ok mix", notes)

    # план ИИ без Ollama и интернета: подменяем речь, ответ ИИ и поиск фото
    editor._cached_words = lambda *a: [[0.2, 0.6, " Дом"], [0.7, 1.4, " в горах."], [2.0, 2.6, " С 1947"], [2.7, 3.5, " года."]]
    editor.ai.available = lambda: True
    editor.ai.edit_plan = lambda sents, frames=None: frames and {"broll": [[0, "full", "house"]], "cards": [[1, "с 1947 года"]]}
    editor.photo_search.search_media = lambda q, dest, k, pick=None: T / "tall.jpg"
    wd = T / "plan"
    wd.mkdir()
    out, notes = editor.process(T / "base.mp4", wd, editor.EditOptions(aspect="9:16", subtitles=True, ai_plan=True))
    assert "🎬 План ИИ: перебивок 1, карточек 1" in notes, notes
    assert "с 1947 года".split()[1] in (wd / "subs.ass").read_text(encoding="utf-8")  # карточка плана рисуется так же, как даты и названия
    red = editor.run([FFMPEG, "-v", "error", "-ss", "1", "-i", str(out), "-frames:v", "1", "-vf", "crop=8:8:0:0",
                      "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])  # на 1-й секунде — красная перебивка на весь экран
    r, g, b = (ord(c) for c in red.stdout[:3])
    assert r > 180 and g < 80 and b < 80, (r, g, b)
    print("ok plan", notes)

    # автомонтаж: ИИ выбирает настройки, музыку и вжухи; выбранное клиентом (1:1) остаётся
    track, sound = editor.music_tracks()[17].name, editor.sfx_tracks()[2].name
    editor.ai.auto_settings = lambda sents, frames, d: frames and {
        "settings": {"sub_preset": "pop", "ai_plan": False, "aspect": "4:5", "hook_text": "Дом в горах"}, "summary": "Реклама дома"}
    editor.ai.correct_words = lambda *a: []
    editor.ai.keywords = lambda *a: []
    editor.ai.key_facts = lambda sents: []
    editor.ai.photo_query = lambda text: "house"
    editor.ai.pick_music = lambda names, sents, frames: track
    editor.ai.plan_whooshes = lambda names, sents: {"track": sound, "phrases": [1]}
    wd = T / "auto"
    wd.mkdir()
    o = editor.EditOptions(auto="run", aspect="1:1")
    out, notes = editor.process(T / "base.mp4", wd, o)
    assert (o.auto, o.aspect, o.sub_anim, o.sub_pos, o.ai_plan, o.music_track) == \
        ("done", "1:1", "pop", "bottom", False, track), o
    assert "🤖 Реклама дома" in notes and "🔊 Звуковые эффекты: 2" in notes, notes  # щелчок на заголовок + вжух на 2-й фразе
    print("ok auto", notes)

    # дата крупной карточкой в момент слова; слайды в начале и в конце — по примеру клиента
    def pixel(path, t, x, y):
        raw = subprocess.run([FFMPEG, "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", "-vf",
                          f"crop=8:8:{x}:{y},scale=1:1,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        return raw[0]
    lavfi("testsrc2=s=720x1280:d=6", "long.mp4", "-f", "lavfi", "-i", "sine=d=6", "-shortest")
    editor._cached_words = lambda *a: [[0.2, 0.6, " Дом"], [0.7, 1.4, " в горах."], [3.0, 3.3, " Построен"], [3.4, 4.0, " в 1947."]]
    editor.ai.key_facts = lambda sents: editor.ai.clean_facts(
        {"facts": [{"phrase": 1, "word": "Построен", "text": "1947", "note": "год постройки"}, {"phrase": 9, "text": "x"}]}, sents)
    white = {"bg": {"type": "solid", "colors": ["#FFFFFF"]}, "elements": [
        {"type": "rect", "x": 0, "y": 0.9, "w": 1, "h": 0.1, "color": "red"}, {"type": "image", "from": [0, 0, 0.5, 0.5]},
        {"type": "text", "text": "Дом", "x": 0.2, "y": 0.6, "w": 0.6, "h": 0.1, "color": "#000", "font": "Нет такого"}, "мусор"]}
    editor.ai.slide_design = lambda ref, text, W, H: editor.slides.clean(white)
    wd = T / "slides"
    wd.mkdir()
    ref = str(T / "tall.jpg")
    out, notes = editor.process(T / "long.mp4", wd, editor.EditOptions(
        aspect="9:16", facts=True, hook=True, hook_text="Дом", intro_ref=ref, cta=True, cta_text="Звони", cta_ref=ref))
    assert "🗓 Даты и названия: 1" in notes and sum("По твоему примеру" in n for n in notes) == 2, notes
    assert 8.5 < editor.get_duration(out) < 9.5 and pixel(out, 1, 100, 1000) > 230 and pixel(out, 8, 100, 1000) > 230
    ass = (wd / "subs.ass").read_text(encoding="utf-8")
    assert "1947" in ass and "год" in ass and pixel(out, 5, 20, 20) < pixel(out, 2.7, 20, 20) * 0.7, "дата без затемнения или не там"
    assert editor.slides.clean({"elements": [{"type": "rect"}]}) is None
    small = editor.shrink(out, 0.5)
    assert small.stat().st_size < 0.6 * 1024 * 1024, small.stat().st_size
    print("ok слайды и даты", notes)

    # название из речи — картинкой с подписью, а не голым текстом; картинки нет — ничего
    editor.ai.key_facts = lambda sents: editor.ai.clean_facts(
        {"facts": [{"phrase": 1, "word": "Построен", "text": "C++", "query": "C++"}]}, sents)
    for found, wd in ((T / "logo.png", T / "name"), (None, T / "name_none")):
        wd.mkdir()
        editor.photo_search.term_image = lambda *a: found
        out, notes = editor.process(T / "long.mp4", wd, editor.EditOptions(aspect="9:16", facts=True, punch=True))
        assert ("🖼 Названия с картинкой: C++" in notes) == bool(found), notes
        assert not (wd / "subs.ass").exists() and any("Смена крупности" in n for n in notes), notes
    print("ok названия", notes)

    # ИИ недоступен и речи нет: ролик всё равно собирается
    editor.ai.available = lambda: False
    editor._cached_words = lambda *a: []
    wd = T / "auto_off"
    wd.mkdir()
    o = editor.EditOptions(auto="run")
    out, notes = editor.process(T / "base.mp4", wd, o)
    assert o.music and not o.subtitles and not o.cut_silence and "стандартной схеме" in notes[0], notes
    print("ok auto без ИИ", notes)
