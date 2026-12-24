"""Картинки к словам: когда в речи звучит «C++», «Python», «Алматы», показываем их картинку.

Где ищем такие слова в расшифровке:
1. словарь terms.txt (как говорят → что искать → подпись);
2. ИИ (Ollama), если запущен: бренды, технологии, люди, места, предметы;
3. без ИИ — слова латиницей в русской/казахской речи (обычно это названия: iPhone, Figma, Notion).
"""

import logging
import re

import ai
from config import BASE_DIR

log = logging.getLogger("motionbot.terms")
TERMS_FILE = BASE_DIR / "terms.txt"
LATIN = re.compile(r"^[A-Za-z][A-Za-z0-9+#.\-]*[A-Za-z0-9+#]$")
STOP = {"ok", "okay", "wow", "the", "and", "a", "an", "of", "to", "in", "is", "it", "yes", "no", "hi", "bye", "vs",
        "etc", "lol", "omg", "pro", "top", "like", "sorry", "thanks", "hello", "please", "go", "so", "me", "my", "we"}


def load_dictionary() -> list[tuple[re.Pattern, str, str]]:
    result = []
    if not TERMS_FILE.exists():
        return result
    for line in TERMS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.count("=") < 2:
            continue
        pattern, query, label = (x.strip() for x in line.split("=", 2))
        try:
            # (?<!\w) и (?!\w) вместо \b: так работает и с «C++», и с кириллицей
            result.append((re.compile(rf"(?<![\w+#])(?:{pattern})(?![\w+#])", re.IGNORECASE), query, label))
        except re.error as e:
            log.warning("Ошибка в terms.txt (%s): %s", line, e)
    return result


def _tokens(words: list) -> tuple[str, list[int], list[float]]:
    """Склеиваем слова в текст и запоминаем, с какого символа начинается каждое слово."""
    text, starts, times = "", [], []
    for w in words:
        token = w[2].strip()
        if not token:
            continue
        starts.append(len(text))
        times.append(w[0])
        text += token + " "
    return text, starts, times


def _time_at(pos: int, starts: list[int], times: list[float]) -> float:
    i = 0
    while i + 1 < len(starts) and starts[i + 1] <= pos:
        i += 1
    return times[i]


def find_terms(words: list, use_ai: bool, max_items: int = 8, gap: float = 1.5) -> list[tuple[float, str, str]]:
    """Возвращает [(когда звучит, подпись, что искать)], не чаще одной картинки в gap секунд."""
    text, starts, times = _tokens(words)
    if not text:
        return []
    found = []  # (время, подпись, запрос)

    for regex, query, label in load_dictionary():
        m = regex.search(text)
        if m:
            found.append((_time_at(m.start(), starts, times), 0, label, query))

    if use_ai:
        try:
            for word, query, label in ai.term_ideas(text):
                m = re.search(rf"(?<!\w){re.escape(word)}", text, re.IGNORECASE)
                if m:
                    found.append((_time_at(m.start(), starts, times), 1, label or word, query))
        except Exception as e:
            log.warning("ИИ не нашёл слова для картинок: %s", e)

    latin = [w for w in words if LATIN.match(w[2].strip(" .,!?:;«»\"()"))]
    if len(latin) < len(words) * 0.5:  # речь не на английском: латиница — это названия
        for w in latin:
            token = w[2].strip(" .,!?:;«»\"()")
            if token.lower() not in STOP and (len(token) > 2 or not token.isalpha()):
                found.append((w[0], 2, token, token))

    result, seen = [], set()
    for t, _, label, query in sorted(found):  # при равном времени словарь важнее ИИ, ИИ важнее латиницы
        key = label.lower()
        if key in seen or (result and t - result[-1][0] < gap):
            continue
        seen.add(key)
        result.append((t, label, query))
    return result[:max_items]
