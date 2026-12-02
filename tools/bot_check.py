"""Быстрая проверка исправности бота без Telegram: импорт, меню, правки текстом, проверка ответов ИИ.
Потом рендер перебивок (tools/broll_check.py). Запуск: venv/bin/python tools/bot_check.py"""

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
print("ok: импорт, меню, правки, проверка ответов ИИ")

sys.exit(subprocess.call([sys.executable, str(ROOT / "tools" / "broll_check.py")]))
