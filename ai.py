"""Бесплатная локальная ИИ-модель через Ollama (ollama.com). Работает на компьютере, без интернета и оплаты.

Что делает:
- понимает правки любыми словами («сделай повеселее», «подпись жирнее и пожелтее»);
- выбирает самый интересный кусок для короткого ролика;
- придумывает, какие фото поставить, по смыслу речи.

Если Ollama не установлена, бот работает как раньше (правила из edits.py).
"""

import json
import logging
import time
import urllib.request

import styles
from config import OLLAMA_MODEL, OLLAMA_URL

log = logging.getLogger("motionbot.ai")
_checked = (0.0, False)


def available() -> bool:
    """Запущена ли Ollama и скачана ли модель. Проверяем не чаще раза в минуту."""
    global _checked
    if time.time() - _checked[0] < 60:
        return _checked[1]
    ok = False
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        ok = any(n == OLLAMA_MODEL or n.split(":")[0] == OLLAMA_MODEL for n in names)
        if not ok:
            log.warning("Ollama работает, но модели %s нет. Скачай: ollama pull %s", OLLAMA_MODEL, OLLAMA_MODEL)
    except Exception:
        pass
    _checked = (time.time(), ok)
    return ok


def ask_json(system: str, user: str, timeout: int = 120) -> dict:
    body = json.dumps({
        "model": OLLAMA_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.2},
    }).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        content = json.loads(r.read())["message"]["content"]
    log.info("ИИ ответил: %s", content[:500])
    return json.loads(content)


# ---------- 1. Правки свободным текстом ----------

FIELDS = {
    "cut_silence": "bool — убрать паузы",
    "subtitles": "bool — субтитры",
    "music": "bool — фоновая музыка",
    "fades": "bool — плавное появление и затухание",
    "color": "bool — цветокоррекция",
    "photos": "bool — фото в ролике",
    "aspect": '"9:16" | "1:1" | "4:5" | "orig"',
    "max_len": "int — максимальная длина в секундах, 0 = без ограничения",
    "trim_start": "float — сколько секунд отрезать в начале",
    "trim_end": "float — сколько секунд отрезать в конце",
    "language": '"auto" | "ru" | "kk"',
    "sub_color": f'{" | ".join(styles.COLOR_HEX)} или свой цвет "#RRGGBB"',
    "sub_font": " | ".join(f'"{t}"' for t, _, _ in styles.FONTS),
    "sub_size": '"S" | "M" | "L" | "XL"',
    "sub_pos": '"bottom" | "center" | "top"',
    "sub_style": '"outline" (обводка) | "box" (тёмная плашка) | "caps" (капсом)',
    "sub_words": "int — слов на экране за раз: 1, 3 или 7",
    "music_volume": '"low" | "mid" | "high"',
    "color_preset": '"bright" | "warm" | "cold" | "cinema" | "bw"',
    "photo_mode": '"overlay" (поверх) | "background" (фоном за человеком)',
    "smart_cut": "bool — выбрать самый интересный кусок (вместе с max_len)",
}

EDIT_SYSTEM = (
    "Ты помощник видеомонтажёра в Telegram-боте. Клиент пишет правку к ролику на русском или казахском. "
    "Переведи её в изменения настроек. Доступные настройки:\n"
    + "\n".join(f"- {k}: {v}" for k, v in FIELDS.items())
    + "\n\nОтветь JSON: {\"changes\": {настройка: значение}, \"replacements\": [[\"было\", \"стало\"]] — "
    "исправления слов в субтитрах, \"photo_queries\": [\"что искать на английском\"] — если просят добавить фото, "
    "\"summary\": \"коротко по-русски, что поменял\"}. Меняй только то, о чём просят. "
    "Если правка непонятна, верни пустой changes и summary \"\"."
)


def _valid(field: str, value, current):
    """Проверяем значение от ИИ: тип и допустимые варианты. Неверное — None."""
    allowed = {
        "aspect": {"9:16", "1:1", "4:5", "orig"}, "language": {"auto", "ru", "kk"},
        "sub_size": {"S", "M", "L", "XL"}, "sub_pos": {"bottom", "center", "top"},
        "sub_style": {"outline", "box", "caps"}, "music_volume": {"low", "mid", "high"},
        "color_preset": {"bright", "warm", "cold", "cinema", "bw"}, "photo_mode": {"overlay", "background"},
        "sub_font": {t for t, _, _ in styles.FONTS},
    }
    if field in allowed:
        return value if value in allowed[field] else None
    if field == "sub_color":
        try:
            return value if value in styles.COLOR_HEX else styles.to_hex(str(value))
        except ValueError:
            return None
    if isinstance(current, bool):
        return value if isinstance(value, bool) else None
    if isinstance(current, (int, float)):
        try:
            return type(current)(value) if float(value) >= 0 else None
        except (TypeError, ValueError):
            return None
    return None


def parse_edits(text: str, options) -> tuple[list[str], list[str]]:
    """Применяет правку через ИИ. Возвращает (что сделано, запросы для поиска фото)."""
    current = {k: getattr(options, k) for k in FIELDS}
    data = ask_json(EDIT_SYSTEM, f"Текущие настройки: {json.dumps(current, ensure_ascii=False)}\nПравка: {text}")
    done = []
    for field, value in (data.get("changes") or {}).items():
        if field not in FIELDS:
            continue
        value = _valid(field, value, getattr(options, field))
        if value is not None and value != getattr(options, field):
            setattr(options, field, value)
            done.append(f"{field} = {value}")
    for pair in data.get("replacements") or []:
        if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x for x in pair):
            options.replacements.append((pair[0], pair[1]))
            options.subtitles = True
            done.append(f"«{pair[0]}» → «{pair[1]}»")
    queries = [q for q in (data.get("photo_queries") or []) if isinstance(q, str) and q.strip()][:5]
    summary = data.get("summary")
    if done and isinstance(summary, str) and summary.strip():
        done = [summary.strip()]
    return done, queries


# ---------- 2. Лучший кусок для короткого ролика ----------

def sentences(words: list) -> list[dict]:
    """Слова → фразы с временем (разбиваем по точкам и паузам)."""
    result, cur = [], []
    for w in words:
        if cur and w[0] - cur[-1][1] > 0.8:
            result.append(cur)
            cur = []
        cur.append(w)
        if w[2].strip().endswith((".", "!", "?")):
            result.append(cur)
            cur = []
    if cur:
        result.append(cur)
    return [{"i": i, "start": round(s[0][0], 1), "end": round(s[-1][1], 1), "text": "".join(w[2] for w in s).strip()}
            for i, s in enumerate(result)]


def best_clip(words: list, max_len: float) -> tuple[float, float] | None:
    """Выбирает самый интересный связный кусок не длиннее max_len секунд."""
    sents = sentences(words)
    if not sents or sents[-1]["end"] - sents[0]["start"] <= max_len:
        return None
    data = ask_json(
        "Ты монтажёр коротких роликов для Reels и TikTok. Из расшифровки видео выбери подряд идущие фразы, "
        f"которые вместе длятся не больше {max_len:.0f} секунд и образуют самый интересный и законченный фрагмент "
        "(сильное начало, главная мысль). Ответь JSON: {\"first\": номер первой фразы, \"last\": номер последней}.",
        json.dumps(sents, ensure_ascii=False),
    )
    first, last = int(data["first"]), int(data["last"])
    if not (0 <= first <= last < len(sents)):
        return None
    start = max(sents[first]["start"] - 0.2, 0)
    end = sents[last]["end"] + 0.3
    while end - start > max_len and last > first:  # ИИ ошибся с длиной — укорачиваем
        last -= 1
        end = sents[last]["end"] + 0.3
    return start, min(end, start + max_len)


# ---------- 3. Фото по смыслу речи ----------

def photo_ideas(words: list, n: int = 4) -> list[tuple[str, str]]:
    """Что показать на фото. Возвращает [(запрос на английском, слово из речи), ...]"""
    text = "".join(w[2] for w in words).strip()
    data = ask_json(
        f"По расшифровке видео предложи {n} фото, которые красиво проиллюстрируют речь. Для каждого дай "
        "короткий поисковый запрос на английском для фотостока и одно слово из речи (в той же форме, как в тексте), "
        "в момент которого фото показать. Ответь JSON: {\"photos\": [{\"query\": \"...\", \"word\": \"...\"}]}.",
        text[:4000],
    )
    ideas = []
    for p in data.get("photos") or []:
        if isinstance(p, dict) and isinstance(p.get("query"), str) and p["query"].strip():
            ideas.append((p["query"].strip(), str(p.get("word") or "").strip()))
    return ideas[:n]
