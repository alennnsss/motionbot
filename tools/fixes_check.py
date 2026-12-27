"""Исправления слов в субтитрах: одно слово и несколько слов подряд, в том числе через перенос строки.
Запуск: venv/bin/python tools/fixes_check.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import subs  # noqa: E402

lines = [[[0, 1, " Я"], [1, 2, " прохожу"], [2, 3, " Си"], [3, 4, " плюс"]],
         [[4, 5, " плюс."], [5, 6, " Рион"], [6, 7, " строит"]],
         [[7, 8, " Harvard"], [8, 9, " Mark"], [9, 10, " Второй"]]]
subs.apply_word_fixes(lines, [("Си плюс плюс", "C++"), ("Рион", "RION"), ("Harvard Mark Второй", "Harvard Mark II")])
text = [" ".join(w[2].strip() for w in ln) for ln in lines]
assert text == ["Я прохожу C++.", "RION строит", "Harvard Mark II"], text
assert lines[0][2][:2] == [2, 5], lines[0][2]  # «C++» звучит от «Си» до конца второго «плюс»
lines = [[[0, 1, "Он"], [1, 2, "они"], [2, 3, "Магжоном,"], [3, 4, "городе"], [4, 5, "город"]]]
subs.apply_word_fixes(lines, [("он", "я"), ("магжон", r"Магжан\1"), ("город", "село")])
assert [w[2] for w in lines[0]] == ["я", "они", r"Магжан\1ом,", "городе", "село"], lines  # целое слово; с окончанием — если точного нет
assert subs.fix_text("Маша и Машаня", [("маша", "Магжан")]) == "Магжан и Машаня"
print("ok")
