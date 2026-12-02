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
from editor import EditOptions  # noqa: E402

# меню и вопросы
questions = {q[0]: [v for _, v in q[2]] for q in bot.questions_for("photos")}
assert set(questions["photo_mode"]) == {"overlay", "background"}, questions
assert set(questions["photo_style"]) == {"card", "top", "full"}, questions
bot.main_menu(EditOptions())

# правки обычными словами
for text, field, value in [("поставь фото на весь экран", "photo_style", "full"),
                           ("раздели экран пополам", "photo_style", "top"),
                           ("фото на пол экрана", "photo_style", "top"),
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
print("ok: импорт, меню, правки, проверка ответов ИИ, образцы плана")

sys.exit(subprocess.call([sys.executable, str(ROOT / "tools" / "broll_check.py")]))
