"""ИИ бота: Claude API (ANTHROPIC_API_KEY), бесплатный облачный ИИ с OpenAI-совместимым API (LLM_API_URL: NVIDIA, Gemini,
Groq, OpenRouter, Qwen) и локальная Ollama (ollama.com) — по очереди, кто доступен и ответил.

Что делает:
- понимает правки любыми словами («сделай повеселее», «подпись жирнее и пожелтее»);
- выбирает самый интересный кусок для короткого ролика;
- придумывает, какие фото поставить, по смыслу речи.

Если Ollama не установлена, бот работает как раньше (правила из edits.py).
"""

import base64
import difflib
import io
import json
import logging
import re
import time
import urllib.error
import urllib.request

from PIL import Image

import slides
import styles
import subs
import titles
from config import (ANTHROPIC_API_KEY, CLAUDE_MODEL, LLM_API_KEY, LLM_API_URL, LLM_MODEL, LLM_VISION_MODEL, MUSIC_DIR,
                    OLLAMA_MODEL, OLLAMA_URL, OLLAMA_VISION_MODEL, SFX_DIR)

log = logging.getLogger("motionbot.ai")
_checked = {}  # модель → (когда проверяли, есть ли)
_claude = None
_resting = {}  # модель облачного ИИ → до какого времени её не спрашиваем: занята, исчерпала лимит или молчит
_key_bad_until = 0.0  # Claude ответил «неверный ключ»: столько времени считаем, что ИИ нет, и говорим об этом честно
# "ai" — подберёт ИИ по смыслу ролика, "random" — случайный, иначе имя файла
MUSIC_CHOICES = ["ai", "random", *sorted(p.name for p in MUSIC_DIR.glob("*.mp3"))]
SFX_CHOICES = ["ai", "random", *sorted(p.name for p in (SFX_DIR / "whoosh").glob("*.mp3"))]


def _claude_ok() -> bool:
    return bool(ANTHROPIC_API_KEY) and time.time() > _key_bad_until


def _llm_model(vision: bool = False) -> str:
    """Модель облачного OpenAI-совместимого ИИ для задачи; "" — не настроен или нет модели, которая видит картинки."""
    if not (LLM_API_URL and LLM_API_KEY and LLM_MODEL):
        return ""
    return LLM_VISION_MODEL if vision else LLM_MODEL


def available(model: str = OLLAMA_MODEL, vision: bool = False) -> bool:
    """Есть ли ИИ: Claude, облачный OpenAI-совместимый или запущенная Ollama со скачанной моделью.
    vision — нужна модель, которая видит картинки. Ollama проверяем не чаще раза в минуту."""
    if _claude_ok() or _llm_model(vision):  # Claude умеет всё, включая картинки
        return True
    return _ollama_has(model)


def _ollama_has(model: str) -> bool:
    if not model:
        return False
    when, ok = _checked.get(model, (0.0, False))
    if time.time() - when < 60:
        return ok
    ok = False
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            names = [m["name"] for m in json.loads(r.read()).get("models", [])]
        ok = any(n == model or n.split(":")[0] == model for n in names)
        if not ok:
            log.warning("Ollama работает, но модели %s нет. Скачай: ollama pull %s", model, model)
    except Exception:
        pass
    _checked[model] = (time.time(), ok)
    return ok


def ask_json(system: str, user: str, timeout: int = 120, examples: list | None = None,
             model: str = OLLAMA_MODEL, images: list | None = None, best: bool = False) -> dict:
    """examples: [(вопрос, ответ)] — образцы, как отвечать (few-shot), идут перед настоящим вопросом.
    images: картинки (base64) к вопросу — для модели, которая видит.
    best: важно качество, а не скорость — облачные модели спрашиваем с конца списка.
    Спрашивает по очереди Claude, облачный ИИ, Ollama: упал или отказал один — отвечает следующий."""
    must_see = bool(images) and model != OLLAMA_MODEL  # без картинок вопрос теряет смысл (проверка фото, слайд)
    tries = []
    if _claude_ok():
        tries.append(("Claude", lambda: _ask_claude(system, user, timeout, examples, images)))
    llm = _llm_model(vision=True) if images else ""
    if llm or (not must_see and _llm_model()):  # нет модели со зрением — кадры лишь подсказка, спросим текстом
        for name in _awake(llm or LLM_MODEL, best):
            tries.append((name, lambda name=name: _ask_openai(name, system, user, min(timeout, 90 if best else 30), examples,
                                                              images if llm else None)))
    if _ollama_has(model):
        tries.append((model, lambda: _ask_ollama(system, user, timeout, examples, model, images)))
    if not tries:
        raise RuntimeError("ИИ недоступен: нет ключа Claude, облачного ИИ и запущенной Ollama")
    for i, (name, ask) in enumerate(tries):
        try:
            return ask()
        except Exception as e:
            if i == len(tries) - 1:
                raise
            log.warning("%s не ответил (%s), спрашиваю %s", name, str(e)[:200], tries[i + 1][0])


def _awake(models: str, best: bool) -> list[str]:
    """Модели из списка через запятую, кроме отдыхающих. Отдыхают все — одна, которая освободится раньше."""
    names = [m.strip() for m in models.split(",") if m.strip()]
    if best:
        names.reverse()
    return [m for m in names if _resting.get(m, 0) < time.time()] or [min(names, key=_resting.get)]


def _json_from(text: str) -> dict:
    """Ответ модели → JSON: рассуждения <think>…</think> и ```json вокруг отбрасываем."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    return json.loads(text[text.find("{"):text.rfind("}") + 1])


def _ask_openai(model: str, system: str, user: str, timeout: int, examples: list | None, images: list | None) -> dict:
    """OpenAI-совместимый API (NVIDIA NIM, Gemini, Groq, OpenRouter, Qwen). response_format не шлём: его понимают не все."""
    shots = [{"role": r, "content": c} for q, a in examples or [] for r, c in (("user", q), ("assistant", a))]
    content = [{"type": "text", "text": user}, *({"type": "image_url", "image_url": {"url": f"data:{_media_type(i)};base64,{i}"}}
                                                for i in images)] if images else user
    body = json.dumps({
        "model": model, "temperature": 0.2, "max_tokens": 8000,
        "messages": [{"role": "system", "content": system + "\nОтвечай только JSON-объектом, без пояснений и без ```."},
                     *shots, {"role": "user", "content": content}],
    }).encode()
    req = urllib.request.Request(f"{LLM_API_URL}/chat/completions", data=body, headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {LLM_API_KEY}", "User-Agent": "motionbot"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="replace")
        if e.code in (401, 403):  # громко: иначе неверный ключ прячется за запасным ИИ и никто не замечает
            log.error("Облачный ИИ %s не принял LLM_API_KEY (%s): %s", LLM_API_URL, e.code, detail)
        if e.code == 429 or e.code >= 500:
            _resting[model] = time.time() + 60
        raise RuntimeError(f"{model}: HTTP {e.code} {detail}") from e
    except OSError:  # не ответила вовремя
        _resting[model] = time.time() + 60
        raise
    text = data["choices"][0]["message"].get("content") or ""
    log.info("%s ответил: %s", model, text[:500])
    return _json_from(text)


def llm_error() -> str | None:
    """Проверка облачного ИИ при запуске (бесплатный запрос списка моделей): текст ошибки или None."""
    if not _llm_model():
        return None
    req = urllib.request.Request(f"{LLM_API_URL}/models", headers={"Authorization": f"Bearer {LLM_API_KEY}",
                                                                   "User-Agent": "motionbot"})
    try:
        with urllib.request.urlopen(req, timeout=15):
            return None
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}" if e.code in (401, 403) else None  # 404 и т.п.: провайдер без /models, ключ не при чём
    except Exception as e:
        log.warning("Не проверил облачный ИИ: %s", e)
        return None


def _ask_ollama(system: str, user: str, timeout: int, examples: list | None, model: str, images: list | None) -> dict:
    shots = [{"role": r, "content": c} for q, a in examples or [] for r, c in (("user", q), ("assistant", a))]
    question = {"role": "user", "content": user, **({"images": images} if images else {})}
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system}, *shots, question],
        "format": "json",
        "stream": False,
        "think": False,  # рассуждения вслух не нужны, нужен короткий JSON
        "options": {"temperature": 0.2},
    }).encode()
    req = urllib.request.Request(f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        content = json.loads(r.read())["message"]["content"]
    log.info("ИИ ответил: %s", content[:500])
    return json.loads(content)


def _client():
    import anthropic
    global _claude
    if _claude is None:
        _claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _claude


def key_error() -> str | None:
    """Проверка ключа при запуске (бесплатный запрос). Возвращает текст ошибки, если Claude ключ не принял."""
    global _key_bad_until
    if not ANTHROPIC_API_KEY:
        return None
    import anthropic
    try:
        _client().models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
        _key_bad_until = time.time() + 600
        return str(e)
    except Exception as e:  # нет сети и т.п. — это не про ключ
        log.warning("Не проверил ключ Claude: %s", e)
    return None


def _media_type(b64: str) -> str:
    return {"iVBOR": "image/png", "UklGR": "image/webp", "R0lGO": "image/gif"}.get(b64[:5], "image/jpeg")


def _ask_claude(system: str, user: str, timeout: int, examples: list | None, images: list | None) -> dict:
    import anthropic
    global _key_bad_until
    shots = [{"role": r, "content": c} for q, a in examples or [] for r, c in (("user", q), ("assistant", a))]
    content = [{"type": "image", "source": {"type": "base64", "media_type": _media_type(i), "data": i}}
               for i in images or []] + [{"type": "text", "text": user}]
    try:
        resp = _client().with_options(timeout=max(timeout, 60)).beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=system + "\nОтвечай только JSON-объектом, без пояснений и без ```.",
            messages=[*shots, {"role": "user", "content": content}],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # если модель откажет по правилам безопасности, ответит запасная
        )
    except anthropic.AuthenticationError:
        _key_bad_until = time.time() + 600
        log.error("Claude не принял ANTHROPIC_API_KEY: все функции ИИ выключены, поменяй ключ")
        raise
    except anthropic.BadRequestError as e:
        if "credit balance" in str(e):  # деньги кончились: честно говорим «ИИ недоступен», а не «фото не нашлись»
            _key_bad_until = time.time() + 600
            log.error("На счёте Claude кончились деньги: все функции ИИ выключены, пополни баланс")
        raise
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude отказался отвечать: {resp.stop_details}")
    text = "".join(b.text for b in resp.content if b.type == "text")
    log.info("Claude ответил: %s", text[:500])
    return _json_from(text)


# ---------- 1. Правки свободным текстом ----------

FIELDS = {
    "cut_silence": "bool — убрать паузы",
    "subtitles": "bool — субтитры",
    "music": "bool — фоновая музыка",
    "fades": "bool — плавное появление и затухание",
    "color": "bool — цветокоррекция",
    "photos": "bool — фото в ролике",
    "aspect": '"9:16" | "1:1" | "4:5" | "orig"',
    "reframe": "bool — широкое видео в вертикальный кадр: обрезать по человеку на весь кадр, а не ставить полосой на размытый фон",
    "max_len": "int — максимальная длина в секундах, 0 = без ограничения",
    "trim_start": "float — сколько секунд отрезать в начале",
    "trim_end": "float — сколько секунд отрезать в конце",
    "language": '"auto" | "ru" | "kk"',
    "sub_lang": '"" (на языке речи) | "ru" | "kk" | "en" — перевести субтитры',
    "sub_color": f'{" | ".join(styles.COLOR_HEX)} или свой цвет "#RRGGBB"',
    "sub_font": " | ".join(f'"{t}"' for t, _, _ in styles.FONTS),
    "sub_size": '"S" | "M" | "L" | "XL"',
    "sub_pos": '"bottom" | "center" | "top"',
    "sub_style": '"outline" (обычный) | "caps" (капсом)',
    "sub_words": "int — слов на экране за раз: 1-4",
    "music_track": " | ".join(f'"{n}"' for n in MUSIC_CHOICES) + ' — трек; "ai" = подобрать по смыслу ролика',
    "music_volume": '"low" | "mid" | "high"',
    "color_preset": '"bright" | "warm" | "cold" | "cinema" | "bw"',
    "photo_mode": '"overlay" (поверх) | "background" (за человеком) | "mix" (вперемешку: за человеком, на весь экран, карточкой, сверху)',
    "sfx": "bool — звуковые эффекты: вжух, когда появляется фото",
    "sfx_track": " | ".join(f'"{n}"' for n in SFX_CHOICES) + ' — какой вжух; "ai" = ИИ сам выберет звук и моменты',
    "sfx_volume": '"low" | "mid" | "high"',
    "smart_cut": "bool — выбрать самый интересный кусок (вместе с max_len)",
    "sub_anim": "анимация субтитров: " + " | ".join(f'"{k}" ({v})' for k, v in subs.ANIMATION_NAMES.items()),
    "photo_style": '"card" (карточка сверху) | "top" (верхняя половина кадра) | "full" (на весь экран) — как показывать картинки',
    "term_images": "bool — сам показывать картинку/логотип, когда в речи звучит название (C++, Python, город)",
    "sub_hl_color": "цвет подсветки слов, как sub_color",
    "sub_keywords": "bool — выделять важные слова цветом",
    "sub_emotions": "bool — анимировать эмоциональные слова (радость прыгает, злость дрожит, любовь бьётся)",
    "punch": "bool — смена крупности кадра на каждой второй фразе (наезд на лицо)",
    "remove_fillers": "bool — вырезать слова-паразиты (э-э, ну, короче)",
    "audio_clean": "bool — убрать шум и выровнять громкость голоса",
    "hook": "bool — заголовок в первые секунды",
    "hook_style": "вид заголовка: \"auto\" | " + " | ".join(f'"{k}" ({v[0]})' for k, v in titles.INTROS.items()),
    "hook_text": "str — текст заголовка (пусто = придумать)",
    "cta": "bool — финальный слайд с призывом",
    "cta_text": "str — текст финального слайда",
    "cta_style": "вид финального слайда: \"auto\" | " + " | ".join(f'"{k}" ({v[0]})' for k, v in titles.OUTROS.items()),
    "cta_bg": "цвет фона финального слайда, как sub_color",
    "ai_plan": "bool — монтаж как у агентства: ИИ сам ставит перебивки",
    "facts": "bool — когда звучит дата, цена, цифра или важное название, показать его крупной карточкой над человеком",
}

EDIT_SYSTEM = (
    "Ты помощник видеомонтажёра в Telegram-боте. Клиент пишет правку к ролику на русском или казахском. "
    "Переведи её в изменения настроек. Доступные настройки:\n"
    + "\n".join(f"- {k}: {v}" for k, v in FIELDS.items())
    + "\n\nОтветь JSON: {\"changes\": {настройка: значение}, \"replacements\": [[\"было\", \"стало\"]] — "
    "исправления слов в субтитрах и заголовках («было» — ровно как в ролике), \"photo_queries\": [\"что искать на английском\"] — если просят добавить фото, "
    "\"summary\": \"коротко по-русски, что поменял\"}. Меняй только то, о чём просят. "
    "Если правка непонятна, верни пустой changes и summary \"\"."
)


def _valid(field: str, value, current):
    """Проверяем значение от ИИ: тип и допустимые варианты. Неверное — None."""
    allowed = {
        "aspect": {"9:16", "1:1", "4:5", "orig"}, "language": {"auto", "ru", "kk"}, "sub_lang": {"", "ru", "kk", "en"},
        "sub_size": {"S", "M", "L", "XL"}, "sub_pos": {"bottom", "center", "top"},
        "sub_style": {"outline", "caps"}, "music_volume": {"low", "mid", "high"},
        "color_preset": {"bright", "warm", "cold", "cinema", "bw"}, "photo_mode": {"overlay", "background", "mix"},
        "sfx_volume": {"low", "mid", "high"},
        "music_track": set(MUSIC_CHOICES), "sfx_track": set(SFX_CHOICES),
        "sub_font": {t for t, _, _ in styles.FONTS},
        "sub_anim": set(subs.ANIMATIONS), "photo_style": {"card", "top", "full"},
        "hook_style": {"auto", *titles.INTROS}, "cta_style": {"auto", *titles.OUTROS},
    }
    if field in allowed:
        return value if value in allowed[field] else None
    if field in ("hook_text", "cta_text"):
        return value.strip()[:150] if isinstance(value, str) else None
    if field in ("sub_color", "sub_hl_color", "cta_bg"):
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
    return _apply(data, options)


def _apply(data: dict, options) -> tuple[list[str], list[str]]:
    """Ответ ИИ (changes, replacements, photo_queries) → настройки. Возвращает (что сделано, запросы фото)."""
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


# ---------- 1б. Промпт клиента + опрос ----------

PROMPT_SYSTEM = (
    "Ты монтажёр коротких роликов в Telegram-боте. Клиент прислал видео и своими словами описал, каким хочет "
    "ролик. Поставь настройки, которые прямо следуют из описания, а о важном, что неясно, спроси опросом с "
    "кнопками. Доступные настройки:\n"
    + "\n".join(f"- {k}: {v}" for k, v in FIELDS.items())
    + "\n\nОтветь JSON: {\"changes\": {настройка: значение}, \"photo_queries\": [\"что искать на английском\"], "
    "\"questions\": [{\"field\": настройка, \"question\": \"вопрос клиенту\", "
    "\"options\": [{\"label\": \"текст кнопки с эмодзи\", \"value\": значение настройки}]}], "
    "\"summary\": \"коротко по-русски, как понял задачу\"}. Правила: 0-4 вопроса, только о том, что сильно "
    "влияет на ролик и не ясно из описания; в каждом 2-5 вариантов; не спрашивай то, что уже поставил в changes; "
    "вопросы и кнопки на языке клиента. Текст заголовка (hook_text) и финального слайда (cta_text) можешь "
    "придумать сам по описанию."
)


def prompt_plan(text: str, options) -> tuple[list[str], list[str], list]:
    """Промпт клиента → (что поставил, запросы фото, вопросы опроса в формате bot.questions_for)."""
    current = {k: getattr(options, k) for k in FIELDS}
    data = ask_json(PROMPT_SYSTEM, f"Текущие настройки: {json.dumps(current, ensure_ascii=False)}\nОписание: {text}")
    done, queries = _apply(data, options)
    quiz = []
    for q in data.get("questions") or []:
        if not (isinstance(q, dict) and q.get("field") in FIELDS and isinstance(q.get("question"), str)):
            continue
        answers = []
        for opt in q.get("options") or []:
            if isinstance(opt, dict) and isinstance(opt.get("label"), str) and opt["label"].strip():
                value = _valid(q["field"], opt.get("value"), getattr(options, q["field"]))
                if value is not None:
                    answers.append((opt["label"].strip()[:60], value))
        if len(answers) >= 2:
            quiz.append((q["field"], q["question"].strip()[:300], answers[:5]))
    summary = data.get("summary")
    if isinstance(summary, str) and summary.strip():
        done = [summary.strip()]
    return done, queries, quiz[:4]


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


# ---------- 2б. План монтажа: перебивки и карточки ----------

QUERY_RULES = (
    "query — 2-4 слова на английском для фотостока: предмет, место или действие, которое можно сфотографировать и "
    "сразу узнать. Бери то, о чём фраза на самом деле, а не первое попавшееся слово, и переводи смысл, а не буквы: "
    "«поднять продажи» — \"shop customer paying\", а не \"lifting\". Без абстракций и настроений (success, growth, "
    "happy). Дату показывай событием или приметой времени, а не календарём: «31 декабря» — \"new year family dinner\", "
    "\"christmas tree lights\". Запросы в одном ролике не повторяй. Нечего показать — фразу пропусти"
)

PLAN_SYSTEM = (
    "Ты монтажёр рекламных Reels для агентства. Тебе дают фразы ролика с номерами и временем. Реши, где показать "
    "перебивку вместо говорящего человека и где поставить инфо-карточку. Правила:\n"
    "- перебивка примерно на каждой второй-третьей фразе, но человек должен быть в кадре не меньше половины времени;\n"
    "- первая фраза — с перебивкой, если она про предмет (дом, товар, место), а не про человека;\n"
    "- layout \"full\" — на весь экран, когда фраза описывает то, что можно показать; \"top\" — сверху, "
    "когда человек объясняет, а картинка поясняет;\n"
    f"- {QUERY_RULES};\n"
    "- карточка — только для числа, даты, цены, термина, перевода или короткого перечисления (\"трубы, вентиляция, "
    "электрика\"; перебивку на эту фразу не ставь), до 5 слов и 40 знаков, на языке ролика, редко (1-3 на ролик);\n"
    "- интервью или отзыв (вопросы и ответы): перебивок нет или одна-две, вместо них карточки к главным ответам;\n"
    "- не выдумывай фактов, которых нет во фразе;\n"
    "- если приложены кадры ролика (подписаны номерами фраз), смотри, что в кадре: не закрывай перебивкой момент, "
    "где на экране уже показывают важное (товар, экран, документ, жест); \"top\" не ставь, если голова человека "
    "в верхней трети кадра — она уйдёт под картинку, бери \"full\"; query подбирай под обстановку ролика "
    "(офис, улица, класс), а не в отрыве от неё.\n"
    "Ответь JSON: {\"broll\": [{\"phrase\": номер, \"layout\": \"full\"|\"top\", \"query\": \"...\"}], "
    "\"cards\": [{\"phrase\": номер, \"text\": \"...\"}]}."
)


def edit_plan(sents: list[dict], frames: list[tuple[int, str]] | None = None) -> dict:
    """Перебивки и карточки по фразам. Возвращает {"broll": [[номер, layout, запрос]], "cards": [[номер, текст]]}.
    frames: [(номер фразы, jpg в base64)] — кадры ролика, чтобы ИИ видел, что в кадре и где лицо."""
    if not sents:
        return {"broll": [], "cards": []}
    short = [{"i": s["i"], "t": f'{s["start"]:.0f}-{s["end"]:.0f}', "text": s["text"]} for s in sents]
    user = json.dumps(short, ensure_ascii=False)[:7000]
    if frames:
        user += "\nКадры ролика по порядку — к фразам " + ", ".join(str(i) for i, _ in frames)
    data = ask_json(PLAN_SYSTEM, user, examples=plan_examples(), images=[b for _, b in frames or []] or None)
    return clean_plan(data, sents)


def plan_examples() -> list[tuple[str, str]]:
    """Образцы монтажа из plan_examples.json (размечены по роликам, которые клиент прислал как эталон)."""
    from config import BASE_DIR
    path = BASE_DIR / "plan_examples.json"
    if not path.exists():
        return []
    return [(json.dumps(ex["phrases"], ensure_ascii=False), json.dumps(ex["plan"], ensure_ascii=False))
            for ex in json.loads(path.read_text(encoding="utf-8"))]


def clean_plan(data: dict, sents: list[dict]) -> dict:
    """Проверяем ответ ИИ: номера фраз, варианты, длина текста, не больше перебивок, чем нужно."""
    ids = {s["i"] for s in sents}
    length = sents[-1]["end"] - sents[0]["start"]
    broll, cards, used = [], [], set()
    for it in (data.get("broll") if isinstance(data, dict) else None) or []:
        if not isinstance(it, dict):
            continue
        i, layout, query = it.get("phrase"), it.get("layout"), it.get("query")
        if (isinstance(i, int) and i in ids and i not in used and layout in ("full", "top")
                and isinstance(query, str) and query.strip()):
            broll.append([i, layout, query.strip()[:80]])
            used.add(i)
    for it in (data.get("cards") if isinstance(data, dict) else None) or []:
        if isinstance(it, dict) and isinstance(it.get("phrase"), int) and it["phrase"] in ids:
            text = str(it.get("text") or "").strip()
            if text and len(text) <= 40:
                cards.append([it["phrase"], text])
    # человек в кадре хотя бы половину времени: перебивка ~3 сек, значит не больше одной на 6 сек
    return {"broll": broll[:max(1, int(length / 6))], "cards": cards[:3]}


# ---------- 2в. «ИИ смонтирует всё сам»: настройки, музыка, вжухи ----------

AUTO_FIELDS = ["cut_silence", "remove_fillers", "subtitles", "sub_keywords", "sub_emotions", "audio_clean",
               "punch", "color", "color_preset", "fades", "aspect", "reframe", "max_len", "hook", "hook_text", "hook_style", "cta", "cta_text", "cta_style", "cta_bg",
               "ai_plan", "facts", "music_volume", "sfx_volume"]  # музыка и вжухи есть всегда

AUTO_SYSTEM = (
    "Ты опытный монтажёр Reels и TikTok. Клиент прислал видео и доверил тебе весь монтаж. По фразам и кадрам пойми, "
    "что это за ролик (реклама, экспертный, личный, обучающий, влог), и реши, как его смонтировать. Настройки:\n"
    + "\n".join(f"- {k}: {FIELDS[k]}" for k in AUTO_FIELDS)
    + "\n- sub_preset: готовый стиль субтитров: "
    + " | ".join(f'"{k}" ({title})' for k, (title, _) in subs.PRESETS.items())
    + "\n\nПравила:\n"
    "- стиль единый: серьёзная тема — сдержанные субтитры, спокойный цвет; лёгкая — ярче и динамичнее;\n"
    "- не включай всё подряд: каждый приём должен помогать этому ролику;\n"
    "- max_len: 0, 60, 30 или 15. Сокращай, только если видео длинное и в нём много лишнего, иначе 0;\n"
    "- если в кадре уже есть вшитые субтитры, не ставь свои;\n"
    "- cta включай, только если автор сам к чему-то призывает, и пиши cta_text его словами: не придумывай подарки, "
    "скидки и обещания;\n"
    "- hook_style и cta_style выбирай под тему и разные по духу: «поиск», «уведомление», «сообщение» — для лёгких тем, «обложка», "
    "«текст за человеком» — для экспертных, фото — если тему легко показать картинкой;\n"
    "- hook_text — до 6 слов на языке ролика, только о том, что правда есть в ролике.\n"
    "Ответь JSON: {\"settings\": {настройка: значение}, \"summary\": \"одно предложение клиенту до 120 знаков: что за ролик "
    "и какой монтаж ты выбрал\"}."
)


def _scene(sents: list[dict], frames: list[tuple[int, str]]) -> dict:
    """Фразы и кадры ролика для вопроса к ИИ: аргументы ask_json."""
    short = [{"i": s["i"], "t": f'{s["start"]:.0f}-{s["end"]:.0f}', "text": s["text"]} for s in sents]
    user = "Фразы: " + (json.dumps(short, ensure_ascii=False)[:7000] if any(s["text"] for s in sents) else "речи нет")
    return {"user": user + (f"\nПриложены кадры ролика по порядку: {len(frames)}" if frames else ""),
            "images": [b for _, b in frames] or None}


def auto_settings(sents: list[dict], frames: list, duration: float) -> dict:
    """ИИ выбирает весь монтаж. Возвращает {"settings": {...}, "summary": "..."}, проверяет их clean_auto."""
    scene = _scene(sents, frames)
    data = ask_json(AUTO_SYSTEM, f"Длина: {duration:.0f} сек. {scene['user']}", images=scene["images"])
    return data if isinstance(data, dict) else {}


def clean_auto(data: dict, options) -> dict:
    """Ответ ИИ → только допустимые настройки."""
    raw = data.get("settings")
    raw = raw if isinstance(raw, dict) else {}
    result = {}
    preset = raw.get("sub_preset")
    if isinstance(preset, str) and preset in subs.PRESETS:
        result.update(subs.PRESETS[preset][1])
    for field in AUTO_FIELDS:
        value = _valid(field, raw[field], getattr(options, field)) if isinstance(raw.get(field), (str, int, float)) else None
        if value is not None:
            result[field] = value
    if result.get("max_len") not in (0, 60, 30, 15):
        result.pop("max_len", None)
    if not result.get("cta_text"):  # стандартный текст слайда обещает подарок — без своего текста слайд не ставим
        result.pop("cta", None)
    return result


def key_facts(sents: list[dict]) -> list[list]:
    """Даты, цены, цифры и названия, которые зрителю легче понять, увидев. [[номер фразы, слово, текст, пояснение, статья Википедии или ""]]"""
    data = ask_json(
        "Ты монтажёр Reels. Найди в речи то, что зрителю нужно УВИДЕТЬ текстом, чтобы понять и запомнить: даты, цены, "
        "важные цифры, названия компаний, мест, продуктов, имена, термины. Обычно одно на 5-8 секунд, повторы не бери. "
        "Для каждого дай: phrase — номер фразы, word — слово ровно как во фразе, в момент которого показать, text — "
        "крупный текст до 22 знаков («12 мая 1947», «70% выручки»), note — пояснение до 30 знаков только из сказанного "
        "или пустая строка, query — только для названия, бренда, технологии, места, продукта или человека: точное название "
        "статьи в английской Википедии («C++», «Almaty»), вместо голого текста зритель увидит картинку; для даты, цены и "
        "цифры — пустая строка. Язык ролика, ничего не выдумывай. Если показывать нечего — пустой список. "
        "Ответь JSON: {\"facts\": [{\"phrase\": 0, \"word\": \"...\", \"text\": \"...\", \"note\": \"...\", \"query\": \"...\"}]}.",
        _scene(sents, [])["user"])
    return clean_facts(data, sents)


def clean_facts(data: dict, sents: list[dict]) -> list[list]:
    ids, result = {s["i"] for s in sents}, []
    for it in data.get("facts") if isinstance(data.get("facts"), list) else []:
        if (isinstance(it, dict) and isinstance(it.get("phrase"), int) and it["phrase"] in ids
                and isinstance(it.get("text"), str) and 0 < len(it["text"].strip()) <= 32):
            result.append([it["phrase"], str(it.get("word") or "").strip(), it["text"].strip(),
                           str(it.get("note") or "").strip()[:40], str(it.get("query") or "").strip()[:80]])
    return result[:12]


def cta_title(text: str) -> str:
    data = ask_json(
        "Придумай текст финального слайда ролика: призыв до 8 слов на языке ролика. Если автор сам к чему-то призывает, "
        "возьми его призыв. Не обещай подарков, скидок и того, чего в речи нет. Ответь JSON: {\"cta\": \"...\"}.", text[:4000])
    return str(data.get("cta") or "").strip()[:150]


def slide_design(ref_path, text: str, W: int, H: int) -> dict | None:
    """Пример слайда от клиента → описание такого же слайда с нашим текстом (рисует slides.render)."""
    data = ask_json(
        "Ты дизайнер. Клиент прислал картинку-пример слайда. Опиши такой же по стилю слайд для его ролика: повтори фон, "
        "цвета, характер шрифта, расположение и размеры блоков, плашки и линии, но с новым текстом. Чужой текст, ники, "
        "даты и контакты с примера не переноси. Координаты — доли кадра от 0 до 1, x и y — левый верхний угол блока.\n"
        "bg.type: \"solid\", \"gradient\" (сверху вниз, два цвета) или \"video\" (размытый затемнённый кадр ролика — бери, "
        "если на примере фоном фото или человек).\n"
        "elements рисуются по порядку, до 12 штук:\n"
        "- {\"type\": \"rect\", \"x\", \"y\", \"w\", \"h\", \"color\", \"radius\": 0-0.5};\n"
        "- {\"type\": \"image\", \"from\": [x, y, w, h — какой кусок примера вырезать], \"x\", \"y\", \"w\", \"h\", \"radius\"} — только "
        "логотип, товар или рисунок без текста поверх;\n"
        "- {\"type\": \"text\", \"text\", \"x\", \"y\", \"w\", \"h\", \"color\", \"align\": \"left\"|\"center\"|\"right\", \"font\": "
        + "|".join(f'\"{t}\"' for t in slides.FONT_FILES) + "}. Буквы подгоняются под рамку: крупный текст — высокая рамка.\n"
        "Правила: текст клиента передай дословно (можно капсом и разбить на блоки, чтобы выделить слова размером или цветом), "
        "своего не добавляй; текст контрастный к фону, блоки не налезают друг на друга; всё важное — между 0.08 и 0.82 по "
        "высоте и с полями 0.06 по бокам. Ответь JSON: {\"bg\": {\"type\": \"...\", \"colors\": [\"#RRGGBB\"]}, \"elements\": [...]}.",
        f"Кадр {W}×{H}. Текст клиента: {text}", images=[base64.b64encode(open(ref_path, "rb").read()).decode()],
        model=OLLAMA_VISION_MODEL or OLLAMA_MODEL)
    return slides.clean(data)


def pick_music(tracks: list[str], sents: list[dict], frames: list) -> str | None:
    """Трек под настроение ролика: имя из списка."""
    data = ask_json(
        "Ты подбираешь фоновую музыку к короткому ролику. Пойми тему и настроение и выбери один трек из списка: "
        f"{json.dumps(tracks, ensure_ascii=False)}. Музыка не должна спорить со смыслом: к серьёзному или грустному — "
        "не весёлую. Ответь JSON: {\"track\": \"имя из списка\"}.", **_scene(sents, frames))
    return data.get("track") if data.get("track") in tracks else None


def plan_whooshes(sounds: list[str], sents: list[dict]) -> dict:
    """Какой вжух и перед какими фразами. Возвращает {"track": имя или None, "phrases": [номера]}."""
    data = ask_json(
        "Ты звукорежиссёр коротких роликов. Выбери один звук «вжух» из списка под настроение ролика: "
        f"{json.dumps(sounds, ensure_ascii=False)}. И выбери фразы, перед которыми он прозвучит: смена мысли, новый "
        "пункт, неожиданный поворот, главный вывод. Немного: не чаще раза в 5 секунд, не перед первой фразой. "
        "В грустном или очень серьёзном ролике можно ни одной. "
        "Ответь JSON: {\"track\": \"имя из списка\", \"phrases\": [номера фраз]}.", **_scene(sents, []))
    return clean_whooshes(data, sounds, sents)


def clean_whooshes(data: dict, sounds: list[str], sents: list[dict]) -> dict:
    """Проверяем ответ ИИ: звук из списка, фразы существуют, между вжухами не меньше 4 секунд."""
    asked = data.get("phrases") if isinstance(data.get("phrases"), list) else []
    phrases, last = [], sents[0]["start"] if sents else 0
    for s in sents[1:]:
        if s["i"] in asked and s["start"] - last >= 4:
            phrases.append(s["i"])
            last = s["start"]
    return {"track": data.get("track") if data.get("track") in sounds else None, "phrases": phrases}


def _small_jpg(path) -> str:
    """Картинка для ИИ: до 640 пикселей, прозрачное — на сером (белый логотип на белом не виден)."""
    with Image.open(path) as src:
        img = src.convert("RGBA")
    img.thumbnail((640, 640))
    flat = Image.new("RGB", img.size, (128, 128, 128))
    flat.paste(img, mask=img.getchannel("A"))
    buf = io.BytesIO()
    flat.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def pick_images(paths: list, query: str, said: str = "", logo: bool = False) -> list[int] | None:
    """Модель сравнивает найденные картинки и возвращает номера подходящих, лучшая первой.
    None — сравнить нечем (модели нет), тогда берём как нашлось."""
    if not available(OLLAMA_VISION_MODEL, vision=True):
        return None
    data = ask_json(
        "Ты монтажёр Reels и выбираешь картинку, которая появится, пока человек говорит фразу. Картинки пронумерованы по "
        "порядку с 0. Оставь только те, по которым зритель без подписи поймёт, о чём речь: главный предмет кадра — "
        "ровно то, что описано в запросе, и он не спорит со смыслом фразы (материал, эпоха, страна, профессия). "
        + ("Логотип или официальное фото — лучший вариант. " if logo else
           "Не подходят: водяные знаки, коллажи, схемы, скриншоты, рисунки, крупный чужой текст. Архивный снимок — только "
           "если речь о прошлом. Из подходящих выше ставь современные, резкие, с хорошим светом и простой композицией. ")
        + "Если в запросе имя человека, не пытайся узнать его по лицу: подходит фото, где главный предмет — один человек. "
        "Сомневаешься — не бери: лучше без картинки, чем не по теме. "
        "Ответь JSON: {\"good\": [номера подходящих, лучшая первой]}.",
        f"Запрос: {query}" + (f"\nФраза: {said[:400]}" if said else "") + f"\nКартинок: {len(paths)}",
        timeout=90, model=OLLAMA_VISION_MODEL, images=[_small_jpg(p) for p in paths])
    return clean_numbers(data.get("good"), len(paths))


def clean_numbers(value, n: int) -> list[int]:
    """Номера от ИИ → только существующие, без повторов."""
    return list(dict.fromkeys(i for i in value if type(i) is int and 0 <= i < n)) if isinstance(value, list) else []


def place_photos(paths: list, sents: list[dict]) -> list[str]:
    """Фото клиента без подписи → слова из речи, в момент которых показать каждое ("" — не подошло ни к чему)."""
    data = ask_json(
        "Ты монтажёр Reels. Клиент прислал свои фото к ролику, они пронумерованы по порядку с 0. Посмотри, что на каждом, "
        "и найди в речи место, где говорят именно об этом. Дай word — 1-3 слова подряд ровно как в тексте, с них фото "
        "появится. Два фото на одно место не ставь. Если фото ни к чему в речи не подходит, word — пустая строка. "
        "Ответь JSON: {\"photos\": [{\"photo\": 0, \"word\": \"...\"}]}.",
        _scene(sents, [])["user"], timeout=90, model=OLLAMA_VISION_MODEL or OLLAMA_MODEL, images=[_small_jpg(p) for p in paths])
    words = [""] * len(paths)
    for it in data.get("photos") if isinstance(data.get("photos"), list) else []:
        if isinstance(it, dict) and clean_numbers([it.get("photo")], len(paths)) and isinstance(it.get("word"), str):
            words[it["photo"]] = it["word"].strip()
    return words


# ---------- 3. Фото по смыслу речи ----------

def photo_ideas(words: list) -> list[tuple[str, str]]:
    """Что показать на фото. Возвращает [(запрос на английском, слова из речи), ...]"""
    text = "".join(w[2] for w in words).strip()
    n = min(8, max(2, int((words[-1][1] - words[0][0]) / 7))) if words else 0  # одно фото на 7 секунд
    data = ask_json(
        f"Ты монтажёр Reels. По расшифровке ролика выбери до {n} мест, где фото поможет зрителю понять речь, равномерно "
        f"по ролику. Для каждого дай:\n- {QUERY_RULES};\n- word — 1-3 слова подряд из речи ровно как в тексте, в момент "
        "которых фото показать.\nОтветь JSON: {\"photos\": [{\"query\": \"...\", \"word\": \"...\"}]}.",
        text[:4000],
    )
    ideas = []
    for p in data.get("photos") or []:
        if isinstance(p, dict) and isinstance(p.get("query"), str) and p["query"].strip():
            ideas.append((p["query"].strip(), str(p.get("word") or "").strip()))
    return ideas[:n]


# ---------- 4. Ключевые слова в субтитрах ----------

def keywords(lines: list[str]) -> list[tuple[int, str, str]]:
    """Важные и эмоциональные слова в строках субтитров. Возвращает [(номер строки, слово, эмоция)],
    эмоция — ключ subs.EMOTIONS или "" для обычного ключевого слова."""
    numbered = "\n".join(f"{i}: {t}" for i, t in enumerate(lines))
    data = ask_json(
        "Ты делаешь субтитры для Reels. Примерно в каждой четвёртой строке выбери ОДНО самое важное слово (как написано "
        "в строке). Не выбирай служебные слова. "
        "Отдельно отметь слова, которые несут сильную эмоцию, и укажи её: joy (радость, восторг, «круто», «ура»), "
        "surprise (удивление, шок, «вау», «представьте»), anger (злость, возмущение, «бесит»), "
        "sad (грусть, сожаление, потеря), love (любовь, нежность, «обожаю»). Эмоциональных слов немного — "
        "только где эмоция правда есть, обычно 1 на 5-8 строк. У обычного ключевого слова emotion = \"\". "
        "Ответь JSON: {\"items\": [{\"line\": номер, \"word\": \"слово\", \"emotion\": \"...\"}]}.",
        numbered[:6000],
    )
    result = []
    for it in data.get("items") or []:
        try:
            line, word = int(it["line"]), str(it["word"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        emotion = it.get("emotion") if it.get("emotion") in subs.EMOTIONS else ""
        if 0 <= line < len(lines) and word:
            result.append((line, word, emotion))
    return result


LANGS = {"ru": "русский", "kk": "қазақша", "en": "English"}


def translate(lines: list[str], lang: str) -> list[str] | None:
    """Перевод строк субтитров. None — ответ не подошёл (не столько строк), тогда оставляем язык речи."""
    data = ask_json(
        f"Переведи строки субтитров короткого ролика на язык: {LANGS[lang]}. Переводи смысл, живой разговорной речью, "
        "коротко: строка перевода не длиннее исходной больше чем в полтора раза. Имена, бренды и термины не переводи. "
        "Строка уже на нужном языке — оставь как есть. Сколько строк пришло, столько и верни, в том же порядке. "
        "Ответь JSON: {\"lines\": [\"...\"]}.",
        json.dumps(lines, ensure_ascii=False))
    out = data.get("lines") if isinstance(data, dict) else None
    if not (isinstance(out, list) and len(out) == len(lines) and all(isinstance(x, str) and x.strip() for x in out)):
        return None
    return [x.strip() for x in out]


# ---------- 5. Хук-заголовок, исправления, описание ----------

def hook_title(text: str) -> str:
    data = ask_json(
        "Придумай короткий цепляющий заголовок (до 6 слов) для первых 2 секунд вертикального ролика, на языке "
        "ролика. Без кавычек и хэштегов. Ответь JSON: {\"hook\": \"...\"}.", text[:4000])
    return str(data.get("hook") or "").strip()[:80]


def photo_query(text: str) -> str:
    data = ask_json(
        "Подбери фото к титру ролика: придумай запрос для фотостока на английском, 2-4 слова, один понятный предмет, место или "
        "действие по смыслу текста. Не лица крупно и не надписи. Ответь JSON: {\"query\": \"...\"}.", text[:300])
    return str(data.get("query") or "").strip()[:80]


def _misheard(old: str, new: str, dictionary: str) -> bool:
    """Ослышка похожа на верное слово по буквам. Непохожее русское («инженеры» → «исследователи») — ИИ переписал речь.
    Латиницу и слова из словаря не сверяем: «Чат Джи Пи Ти» и ChatGPT по буквам не похожи."""
    if new.lower() in dictionary.lower() or not re.fullmatch(r"[а-яёәғқңөұүһі\s-]+", (old + new).lower()):
        return True
    return difflib.SequenceMatcher(None, old.lower(), new.lower()).ratio() >= 0.5


def correct_words(text: str, dictionary: str) -> list[tuple[str, str]]:
    """Находит слова, которые распознались неправильно (имена, термины), по контексту и словарю."""
    data = ask_json(
        "Это автоматическая расшифровка речи (русский или казахский). Найди слова, которые явно распознаны неверно "
        "(перепутанные имена, названия, термины, казахские слова). Чаще всего ошибаются так: английское слово или "
        "аббревиатура записаны по звучанию или искажены (Чат Джи Пи Ти → ChatGPT, Deep Learn → Deep Learning), номер в "
        "названии записан словом (iPhone пятнадцать → iPhone 15, Windows Одиннадцать → Windows 11), название бренда "
        "из словаря разбито на похожие русские слова. Используй словарь правильных слов: "
        f"{dictionary or '—'}. Не исправляй стиль и пунктуацию, только явные ошибки распознавания. "
        "Ответь JSON: {\"fixes\": [[\"как распознано\", \"как правильно\"]]}. Если ошибок нет — пустой список.",
        text[:6000],
    )
    fixes = []
    for pair in data.get("fixes") or []:
        if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x.strip() for x in pair):
            old, new = pair[0].strip(), pair[1].strip()
            if old.lower() != new.lower() and _misheard(old, new, dictionary):
                fixes.append((old, new))
    return fixes[:30]


def caption_and_hashtags(text: str) -> str:
    data = ask_json(
        "Напиши описание для публикации ролика в Instagram Reels/TikTok на языке ролика: 1–3 коротких предложения "
        "с призывом к действию и 8–12 релевантных хэштегов. Ответь JSON: {\"caption\": \"...\", \"hashtags\": [\"#...\"]}.",
        text[:4000],
    )
    tags = " ".join(t if str(t).startswith("#") else f"#{t}" for t in (data.get("hashtags") or []))
    return f"{str(data.get('caption') or '').strip()}\n\n{tags}".strip()


# ---------- 6. Информация с сайта ----------

def site_facts(page_text: str) -> dict:
    data = ask_json(
        "Это текст с сайта компании или товара. Вытащи то, что пригодится для короткого рекламного ролика. "
        "Ответь JSON: {\"name\": \"название\", \"about\": \"чем занимаются, 1 предложение\", "
        "\"key_points\": [\"3-5 коротких преимуществ\"], \"prices\": [\"цены, если есть\"], "
        "\"contacts\": [\"телефон, адрес, инстаграм\"], \"cta\": \"призыв для финального слайда, до 8 слов\", "
        "\"hook\": \"заголовок до 6 слов\", \"photo_queries\": [\"2-3 запроса на английском для фотостока\"]}. "
        "Пиши на русском. Ничего не выдумывай: если чего-то нет на сайте — пустая строка или пустой список.",
        page_text[:8000],
    )
    return data if isinstance(data, dict) else {}


# ---------- 7. Картинки к словам ----------

def term_ideas(text: str) -> list[tuple[str, str, str]]:
    """Слова из речи, к которым стоит показать картинку. Возвращает [(слово как в тексте, запрос, подпись)]."""
    data = ask_json(
        "Это расшифровка короткого видео. Найди до 8 конкретных вещей, которые зритель захочет УВИДЕТЬ в момент, "
        "когда о них говорят: технологии и языки программирования, бренды, продукты, компании, известные люди, "
        "города и места, конкретные предметы. Не бери общие слова (жизнь, работа, люди). Для каждой дай: word — "
        "слово ровно как в тексте, query — точное название статьи в английской Википедии, label — короткая подпись "
        "на языке ролика (1-3 слова). Ответь JSON: {\"items\": [{\"word\": \"...\", \"query\": \"...\", \"label\": \"...\"}]}.",
        text[:6000],
    )
    items = []
    for it in data.get("items") or []:
        if isinstance(it, dict) and all(isinstance(it.get(k), str) and it[k].strip() for k in ("word", "query")):
            items.append((it["word"].strip(), it["query"].strip(), str(it.get("label") or it["word"]).strip()[:30]))
    return items[:8]


# ---------- 8. Видео с нуля: сценарий ----------

SCRIPT_SYSTEM = (
    "Ты сценарист и режиссёр коротких вертикальных роликов (Reels, TikTok). Клиент описал ролик, видео у него нет: диктор "
    "читает текст, а на экране анимированные сцены. Напиши сценарий.\n"
    "Сцены (type):\n"
    "- \"photo\": фото на весь экран. query — 2-4 слова на английском для фотостока, конкретный предмет или место, а не "
    "абстракция; text — короткая надпись или пустая строка;\n"
    "- \"title\": крупный текст. text — до 6 слов;\n"
    "- \"number\": растущее число. value — число со знаком («70%», «12 000 ₸»), text — что оно значит;\n"
    "- \"list\": пункты по очереди. text — заголовок, items — 2-4 строки до 5 слов;\n"
    "- \"bars\": сравнение столбиками. text — заголовок, items — 2-4 объекта {\"label\": \"...\", \"value\": число}, "
    "unit — единица или пустая строка.\n"
    "Правила:\n"
    "- если длина не указана — 30-40 секунд (6-9 сцен), самое большее 60 секунд и 14 сцен; диктор читает около 14 знаков в секунду;\n"
    "- say — что говорит диктор в этой сцене: одно-два коротких предложения, до 160 знаков, живая речь, в конце точка, "
    "«!» или «?»;\n"
    "- say читает синтезатор: числа, проценты и единицы пиши словами в нужном падеже, иностранные названия — кириллицей "
    "(«Инстаграм»), без сокращений, эмодзи и скобок. На экране (text, value, items) пиши как обычно, цифрами;\n"
    "- первая сцена цепляет за две секунды: вопрос, неожиданный факт или боль зрителя, без приветствий;\n"
    "- чередуй типы, один и тот же не больше двух раз подряд, \"photo\" — примерно половина сцен;\n"
    "- надпись дополняет голос, а не повторяет его слово в слово: субтитры уже есть;\n"
    "- о клиенте, его товаре, ценах, скидках и контактах бери только то, что он написал. Числа — только от клиента или "
    "общеизвестные и точные; не уверен — не ставь number и bars. Ссылки ты открыть не можешь, не придумывай, что там;\n"
    "- язык — как просит клиент, иначе язык описания (русский или казахский); голос того же языка;\n"
    "- bg — тёмный цвет фона, accent — один светлый, хорошо видный на нём; сдержанные, под тему, без неона;\n"
    "- cta — текст финального слайда до 7 слов, без выдуманных обещаний, или пустая строка.\n"
    "Ответь JSON: {\"title\": \"название\", \"voice\": \"ключ голоса\", \"bg\": \"#RRGGBB\", \"accent\": \"#RRGGBB\", "
    "\"cta\": \"...\", \"scenes\": [{\"type\": \"...\", \"say\": \"...\", \"text\": \"...\", ...}]}."
)


def video_script(brief: str, voices: dict, script: dict | None = None, change: str = "") -> dict:
    """Сценарий ролика с нуля, проверяет его scratch.clean. script и change — готовый сценарий и что в нём поменять."""
    user = f"Голоса: {json.dumps(voices, ensure_ascii=False)}\nОписание клиента: {brief[:3000]}"
    if script:
        user += (f"\nГотовый сценарий: {json.dumps(script, ensure_ascii=False)}\nКлиент просит поменять: {change[:1500]}\n"
                 "Верни весь сценарий, остальное не трогай.")
    return ask_json(SCRIPT_SYSTEM, user, timeout=180, best=True)
