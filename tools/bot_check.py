"""Быстрая проверка исправности бота без Telegram: импорт, меню, правки текстом, проверка ответов ИИ.
Потом рендер перебивок (tools/broll_check.py). Запуск: venv/bin/python tools/bot_check.py"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ai  # noqa: E402
import bot  # noqa: E402  импорт = все обработчики и клавиатуры собираются
import edits  # noqa: E402
import subs  # noqa: E402
from editor import EditOptions  # noqa: E402

# меню и вопросы
questions = {q[0]: [v for _, v in q[2]] for q in bot.questions_for("photos")}
assert set(questions["photo_mode"]) == {"overlay", "background", "mix"}, questions
assert set(questions["photo_style"]) == {"card", "top", "full"}, questions
bot.main_menu(EditOptions())

# правки обычными словами
for text, field, value in [("поставь фото на весь экран", "photo_style", "full"),
                           ("раздели экран пополам", "photo_style", "top"),
                           ("фото на пол экрана", "photo_style", "top"),
                           ("даты и названия крупно", "facts", True),
                           ("фото фоном за мной", "photo_mode", "background")]:
    o = EditOptions(photo_files=[["x.jpg", ""]])
    edits.apply_edits(text, o)
    assert getattr(o, field) == value, (text, field, getattr(o, field))

# ответы ИИ проверяются до применения
assert ai._valid("photo_style", "top", "card") == "top"
assert ai._valid("photo_style", "sideways", "card") is None
# план монтажа: мусор от ИИ отбрасывается, перебивок не больше одной на 6 сек
sents = [{"i": i, "start": i * 3.0, "end": i * 3.0 + 2.5, "text": f"фраза {i}"} for i in range(6)]  # 17.5 сек
plan = ai.clean_plan({"broll": [{"phrase": 0, "layout": "full", "query": "house"},
                                {"phrase": 0, "layout": "top", "query": "dup"},      # фраза уже занята
                                {"phrase": 99, "layout": "full", "query": "x"},        # нет такой фразы
                                {"phrase": 2, "layout": "diagonal", "query": "x"},     # нет такой раскладки
                                {"phrase": 3, "layout": "top", "query": "plan"},
                                {"phrase": 4, "layout": "full", "query": "roof"},
                                {"phrase": 5, "layout": "full", "query": "door"}],
                      "cards": [{"phrase": 1, "text": "1947"}, {"phrase": 2, "text": "слишком " * 10}, "junk"]}, sents)
assert plan["broll"] == [[0, "full", "house"], [3, "top", "plan"]], plan  # 17.5 сек → не больше 2
assert plan["cards"] == [[1, "1947"]], plan
assert ai.clean_plan("not a dict", sents) == {"broll": [], "cards": []}
# автомонтаж: мусор от ИИ отбрасывается, слайд без своего текста не ставится
got = ai.clean_auto({"settings": {"sub_preset": "pop", "aspect": "4:5", "max_len": 45, "cta": True, "music": "да",
                                  "color_preset": ["warm"], "bot_token": "x"}}, EditOptions())
assert got == {**bot.subs.PRESETS["pop"][1], "aspect": "4:5"}, got
assert ai.clean_auto({"settings": "junk"}, EditOptions()) == {}
assert ai.clean_auto({"settings": {"cta": True, "cta_text": "Пишите в директ"}}, EditOptions())["cta"] is True
# вжухи: не на первой фразе, не чаще раза в 4 сек, только существующие фразы и звуки
assert ai.clean_whooshes({"track": "нет.mp3", "phrases": [0, 1, 2, 3, 5, 99]}, ["a.mp3"], sents) == \
    {"track": None, "phrases": [2, 5]}
for option, field in (("music", "music_track"), ("sfx", "sfx_track")):
    assert (field, "ai") in [(q[0], v) for q in bot.questions_for(option) for _, v in q[2]], option
# словарь имён идёт в Whisper, только когда ИИ нет и речь ещё не распознана без подсказок
import tempfile  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

import editor  # noqa: E402


def heard(workdir, ai_on: bool) -> list[str]:
    """Какие подсказки получил Whisper (пустой список — взяли готовую расшифровку)."""
    hints = []

    def fake_run(cmd, **_):
        hints.append(cmd[-3])  # аргументы: ... подсказки, файл ответа, движок
        Path(cmd[-2]).write_text("[]", encoding="utf-8")
        return SimpleNamespace(returncode=0)
    with mock.patch.object(ai, "available", lambda *a: ai_on), mock.patch.object(editor.subprocess, "run", fake_run):
        editor._cached_words(Path("a.mp4"), Path(workdir), EditOptions(hotwords="Магжан"), lambda text: None)
    return hints


with tempfile.TemporaryDirectory() as d:
    assert heard(d, ai_on=False) == ["Магжан"]
    assert heard(d, ai_on=True) == [""]
    assert heard(d, ai_on=False) == [], "ИИ отключился посреди монтажа — речь распознаём заново"
# образцы для ИИ сами проходят проверку без потерь — иначе ИИ учится на том, что мы потом выбросим
examples = ai.plan_examples()
assert len(examples) >= 2, "нет plan_examples.json"
for q, a in examples:
    phrases, plan = json.loads(q), json.loads(a)
    ex_sents = [{"i": p["i"], "start": float(p["t"].split("-")[0]), "end": float(p["t"].split("-")[1]), "text": p["text"]}
                for p in phrases]
    got = ai.clean_plan(plan, ex_sents)
    assert got["broll"] == [[b["phrase"], b["layout"], b["query"]] for b in plan["broll"]], got
    assert got["cards"] == [[c["phrase"], c["text"]] for c in plan["cards"]], got
# поиск фото: неподходящее (по проверке ИИ) и нескачавшееся пропускаем, идём к следующему источнику
import tempfile  # noqa: E402

import photos  # noqa: E402
from config import FFMPEG  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    T = Path(tmp)
    for name, color in (("road", "gray"), ("window", "blue")):
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=64x64",
                        "-frames:v", "1", str(T / f"{name}.jpg")], check=True)
    real_json, asked = photos._get_json, []  # Pixabay: просим минимум 3 (меньше — ошибка 400), берём большую картинку
    photos._get_json = lambda url: asked.append(url) or {"hits": [{"largeImageURL": "https://p/1.jpg"}]}
    assert photos._pixabay("дом у моря", 1) == ["https://p/1.jpg"] and "per_page=3" in asked[0], asked
    photos._get_json = real_json
    photos.PEXELS_API_KEY = photos.PIXABAY_API_KEY = ""  # ключи из .env не должны уводить проверку в интернет
    photos._stocksnap = lambda q, n: []
    photos._openverse = lambda q, n: [(T / "missing.jpg").as_uri(), (T / "road.jpg").as_uri()]
    photos._wikimedia = lambda q, n: [(T / "window.jpg").as_uri()]
    seen = []

    def blue_only(paths):  # «ИИ»: подходит только синяя картинка
        seen.append(len(paths))
        return [i for i, p in enumerate(paths) if photos.Image.open(p).convert("RGB").getpixel((5, 5))[2] > 150]

    got = photos.search_photos("panoramic window", 1, T / "out", 7, pick=blue_only)
    assert len(got) == 1 and photos.Image.open(got[0]).convert("RGB").getpixel((5, 5))[2] > 150, got
    assert seen == [1, 1], seen  # серую отбросили, синюю взяли из следующего источника
    assert [p.name for p in (T / "out").iterdir()] == ["web_7_0.jpg"], "лишние кандидаты не удалены"
    assert photos.search_photos("x", 1, T / "out2", 8, pick=lambda paths: []) == []  # ничего не подошло — без фото

    # сайт ответил 429 «слишком много запросов» — его остальные ссылки не трогаем, сразу следующий источник
    real_urlopen, busy = photos.urllib.request.urlopen, []

    def urlopen(req, timeout=0):
        if "busy" in req.full_url:
            busy.append(req.full_url)
            raise photos.urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
        return real_urlopen(req, timeout=timeout)
    photos.urllib.request.urlopen = urlopen
    photos._openverse = lambda q, n: ["https://busy.example/1.jpg", "https://busy.example/2.jpg", (T / "road.jpg").as_uri()]
    got = photos.search_photos("x", 1, T / "out3", 9)
    photos.urllib.request.urlopen = real_urlopen
    assert len(busy) == 1 and got and photos.Image.open(got[0]).convert("RGB").getpixel((5, 5))[2] > 150, (busy, got)

import time  # noqa: E402

import editor  # noqa: E402
# номера от ИИ: мусор, повторы и несуществующие отбрасываются
assert ai.clean_numbers([2, 2, "1", True, 9, 0], 3) == [2, 0] and ai.clean_numbers("junk", 3) == []
# фото встаёт на фразу целиком, а не на первое похожее слово, и не накладывается на соседнее
said = [[1, 1.4, " Стена"], [2, 2.4, " дома."], [6, 6.4, " Подпорная"], [6.5, 7, " стена,"], [7.2, 7.5, " бетон."]]
assert editor.find_spoken("подпорной стены", said, 0) == 6 and editor.find_spoken("крыша", said, 0) is None
slots = editor.overlay_slots(["подпорная стена", "бетон", "стена дома"], 20, 0, said, 3)
assert slots[2] == (1, 4) and slots[0] == (6, 9) and slots[1][0] >= slots[0][1], slots
# субтитры: каждое слово внутри кадра при любом стиле и размере, первое слово строки видно сразу
import re  # noqa: E402

for name, (_, preset) in bot.subs.PRESETS.items():
    for sub_size in ("M", "XL"):
        o = EditOptions(**{**preset, "sub_size": sub_size})
        lines = bot.subs.build_lines([[0, .5, "Қазақстанның"], [.5, 1, "электрификация"], [1, 2, "и"], [2, 3, "дом"]], o, 0, 9)
        with tempfile.TemporaryDirectory() as tmp:
            bot.subs.write_ass(Path(tmp, "s.ass"), lines, o, 720, 1280, {(0, 0): "joy"})
            events = [l for l in Path(tmp, "s.ass").read_text(encoding="utf-8").splitlines() if l.startswith("Dialogue")]
        assert len({line.split("}")[-1] for line in events}) == 4, (name, events)  # у «жирнеет» на слово по 2-3 события
        for line in events:
            x, y = map(int, re.search(r"\\(?:pos|move)\((\d+),(\d+)", line).groups())
            assert 0 < x < 720 and 0 < y < 1280, (name, line)
        assert "\\1a&H90&" not in events[0], (name, events[0])
# факт: внутри кадра, события идут без дыр и не позже конца, шкала — только у процентов
for fact in ("70% выручки", "Harvard Mark II", "Министерство здравоохранения РК", "12 500 ₸"):
    events, bottom = bot.subs.fact_events(1, 1.9, fact, "пояснение из сказанного", bot.editor.slides.count_frames(fact), "MB Montserrat", "&H00FFFFFF", 720, 1280)
    assert 0 < bottom < 1280 * 0.3 and all(1 <= t0 < t1 <= 1.9 + 1e-6 for t0, t1, *_ in events), (fact, bottom)
    assert all(0 <= int(re.search(r"\\pos\((-?\d+)", e[3]).group(1)) < 720 for e in events), fact
    assert any(e[3].endswith("}" + fact.split()[0]) for e in events) and ("\\fscx70" in str(events).replace("\\\\", "\\")) == ("%" in fact), fact
# поиск фото идёт параллельно, но порядок результатов — как у запросов
assert editor.parallel(lambda x: (time.sleep(0.1 * (3 - x)), x)[1], range(3)) == [0, 1, 2]
# кадр по человеку: рамка там, где больше всего человека; двое по краям в рамку не влезут — не кадрируем
assert editor.crop_x([0, 0, 0, 0, 0, 0, 0.3, 0.4, 0.3, 0], 0.3) == 6 / 7
assert editor.crop_x([0.5, 0.5, 0, 0, 0], 0.4) == 0.0
assert editor.crop_x([0.45, 0, 0, 0, 0, 0, 0, 0, 0, 0.55], 0.3) is None
o = EditOptions()
edits.apply_edits("кадрируй по человеку", o)
assert o.reframe and o.aspect == "9:16"
edits.apply_edits("покажи видео целиком", o)
assert not o.reframe
assert ai._valid("reframe", True, False) is True
o = EditOptions()
edits.apply_edits("переведи субтитры на казахский", o)
assert o.sub_lang == "kk" and o.language == "auto" and o.subtitles
edits.apply_edits("субтитры на казахском", o)
assert o.language == "kk"
edits.apply_edits("субтитры на английском", o)
assert o.sub_lang == "en"
edits.apply_edits("субтитры без перевода", o)
assert o.sub_lang == ""
# ИИ исправляет ослышки, но не переписывает речь
assert ai._misheard("Магжон", "Магжан", "") and ai._misheard("Чат Джи Пи Ти", "ChatGPT", "") and ai._misheard("Маша", "Магжан", "Магжан")
assert not ai._misheard("инженеры", "исследователи", "")
# правка словами: замена слова, вариант титра, настройки не путаются со словами субтитров
for text, want in (("замени Маша на Магжан", ("Маша", "Магжан")), ("вместо Алмата напиши Алматы", ("Алмата", "Алматы")),
                   ("не Маша, а Магжан", ("Маша", "Магжан")), ("исправь «музыка» на «муза»", ("музыка", "муза")),
                   ("поменяй музыку на другую", None), ("измени цвет субтитров на красный", None)):
    assert edits.word_fix(text) == want, (text, edits.word_fix(text))
for text, field, want in (("слайд стиль 3", "cta_style", "split"), ("заголовок: маркер", "hook_style", "marker"),
                          ("заголовок: Маркер для доски", "hook_text", "Маркер для доски"), ("финал: Звони", "cta_text", "Звони")):
    o = EditOptions()
    edits.apply_edits(text, o)
    assert getattr(o, field) == want and (o.hook or o.cta), (text, o)
o = EditOptions(hook_style="cover")
edits.apply_edits("другой стиль заголовка", o)
assert o.hook_style in bot.titles.INTROS and o.hook_style != "cover"
lines = subs.retime([[[0.0, 0.5, "Привет"], [0.5, 2.0, "друзья!"]]], ["Hello friends!"])
assert [w[2] for w in lines[0]] == ["Hello", "friends!"] and lines[0][0][0] == 0.0 and abs(lines[0][-1][1] - 2.0) < 1e-9
print("ok: импорт, меню, правки, проверка ответов ИИ, образцы плана, поиск фото с проверкой, кадр по человеку")

sys.exit(subprocess.call([sys.executable, str(ROOT / "tools" / "broll_check.py")]))
