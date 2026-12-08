"""Проверка голосов «Видео с нуля», запускается при сборке Docker: голос не заработал — сборка падает, старый бот остаётся.
Whisper слушает диктора и печатает, что услышал и насколько субтитры расходятся с голосом (это только для глаз).
Запуск: venv/bin/python tools/voice_check.py"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import scratch  # noqa: E402

TEXTS = {"ru": ["Когда ты последний раз пил кофе из зерна, обжаренного сегодня утром?", "Капучино стоит всего девятьсот тенге.",
                "Открываемся в восемь утра, так что кофе успеешь взять ещё до работы."],
         "kk": ["Бүгін таңертең қуырылған кофені қашан іштіңіз?", "Капучино бағасы тоғыз жүз теңге.", "Бізге қонаққа келіңіз!"]}

for key, (_, _, lang, title) in scratch.VOICES.items():
    script = {"voice": key, "scenes": [{"say": t} for t in TEXTS[lang]]}
    with tempfile.TemporaryDirectory() as tmp:
        scratch.speak(script, Path(tmp))
        voice, lengths, words = scratch.join_voice(script, Path(tmp))
        speed = sum(len(t) for t in TEXTS[lang]) / sum(lengths)
        assert 5 < speed < 30, f"{key}: {speed:.1f} знаков в секунду — это не речь"
        heard = editor.transcribe(voice, lang)
    print(f"ok: {title}, {speed:.1f} знаков/сек, слышно: {''.join(w[2] for w in heard)}")
    if len(heard) == len(words):
        off = [abs(a[0] - b[0]) for a, b in zip(words, heard)]
        print(f"    субтитры расходятся с голосом: в среднем {sum(off) / len(off):.2f} сек, самое большее {max(off):.2f}")
    else:
        print(f"    слов в тексте {len(words)}, услышано {len(heard)}")
