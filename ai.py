"""ИИ бота: Claude API, если в .env есть ANTHROPIC_API_KEY, иначе бесплатная локальная модель Ollama (ollama.com).

Что делает:
- понимает правки любыми словами («сделай повеселее», «подпись жирнее и пожелтее»);
- выбирает самый интересный кусок для короткого ролика;
- придумывает, какие фото поставить, по смыслу речи.

Если Ollama не установлена, бот работает как раньше (правила из edits.py).
"""

import base64
import json
import logging
import time
import urllib.request

import styles
import subs
from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, OLLAMA_MODEL, OLLAMA_URL, OLLAMA_VISION_MODEL

log = logging.getLogger("motionbot.ai")
_checked = {}  # модель → (когда проверяли, есть ли)
_claude = None


def available(model: str = OLLAMA_MODEL) -> bool:
    """Есть ли ИИ: ключ Claude или запущенная Ollama со скачанной моделью. Ollama проверяем не чаще раза в минуту."""
    if ANTHROPIC_API_KEY:
        return True  # Claude умеет всё, включая картинки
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
             model: str = OLLAMA_MODEL, images: list | None = None) -> dict:
    """examples: [(вопрос, ответ)] — образцы, как отвечать (few-shot), идут перед настоящим вопросом.
    images: картинки (base64) к вопросу — для модели, которая видит."""
    if ANTHROPIC_API_KEY:
        return _ask_claude(system, user, timeout, examples, images)
    shots =[{"role": r, "content": c} for q, a in examples or [] for r, c in (("user", q), ("assistant", a))]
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


def _media_type(b64: str) -> str:
    return {"iVBOR": "image/png", "UklGR": "image/webp", "R0lGO": "image/gif"}.get(b64[:5], "image/jpeg")


def _ask_claude(system: str, user: str, timeout: int, examples: list | None, images: list | None) -> dict:
    import anthropic
    global _claude
    if _claude is None:
        _claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    shots = [{"role": r, "content": c} for q, a in examples or [] for r, c in (("user", q), ("assistant", a))]
    content = [{"type": "image", "source": {"type": "base64", "media_type": _media_type(i), "data": i}}
               for i in images or []] + [{"type": "text", "text": user}]
    resp = _claude.with_options(timeout=max(timeout, 60)).beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=system + "\nОтвечай только JSON-объектом, без пояснений и без ```.",
        messages=[*shots, {"role": "user", "content": content}],
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # если модель откажет по правилам безопасности, ответит запасная
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"Claude отказался отвечать: {resp.stop_details}")
    text = "".join(b.text for b in resp.content if b.type == "text")
    log.info("Claude ответил: %s", text[:500])
    return json.loads(text[text.find("{"):text.rfind("}") + 1])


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
    "sub_words": "int — слов на экране за раз: 1-4",
    "music_volume": '"low" | "mid" | "high"',
    "color_preset": '"bright" | "warm" | "cold" | "cinema" | "bw"',
    "photo_mode": '"overlay" (поверх) | "background" (за человеком) | "mix" (вперемешку: за человеком, на весь экран, карточкой, сверху)',
    "sfx": "bool — звуковые эффекты: вжух, когда появляется фото",
    "smart_cut": "bool — выбрать самый интересный кусок (вместе с max_len)",
    "sub_anim": '"pop" (выпрыгивают) | "karaoke" (подсветка текущего слова) | "boxword" (плашка под текущим словом) | '
                '"duo" (маленькие слова + большое акцентное) | "typewriter" (по одному слову) | "slide" (выезжают снизу) | '
                '"bounce" (пружинка) | "blur" (из размытия) | "fade" | "none"',
    "photo_style": '"card" (карточка сверху) | "top" (верхняя половина кадра) | "full" (на весь экран) — как показывать картинки',
    "term_images": "bool — сам показывать картинку/логотип, когда в речи звучит название (C++, Python, город)",
    "sub_hl_color": "цвет подсветки слов, как sub_color",
    "sub_keywords": "bool — выделять важные слова цветом и ставить эмодзи",
    "sub_emotions": "bool — анимировать эмоциональные слова (радость прыгает, злость дрожит, любовь бьётся)",
    "remove_fillers": "bool — вырезать слова-паразиты (э-э, ну, короче)",
    "autozoom": "bool — лёгкий наезд камеры на фразах",
    "audio_clean": "bool — убрать шум и выровнять громкость голоса",
    "hook": "bool — заголовок в первые секунды",
    "hook_text": "str — текст заголовка (пусто = придумать)",
    "cta": "bool — финальный слайд с призывом",
    "cta_text": "str — текст финального слайда",
    "cta_bg": "цвет фона финального слайда, как sub_color",
    "ai_plan": "bool — монтаж как у агентства: ИИ сам ставит перебивки и инфо-карточки",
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
        "color_preset": {"bright", "warm", "cold", "cinema", "bw"}, "photo_mode": {"overlay", "background", "mix"},
        "sfx_volume": {"low", "mid", "high"},
        "sub_font": {t for t, _, _ in styles.FONTS},
        "sub_anim": set(subs.ANIMATIONS), "photo_style": {"card", "top", "full"},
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

PLAN_SYSTEM = (
    "Ты монтажёр рекламных Reels для агентства. Тебе дают фразы ролика с номерами и временем. Реши, где показать "
    "перебивку вместо говорящего человека и где поставить инфо-карточку. Правила:\n"
    "- перебивка примерно на каждой второй-третьей фразе, но человек должен быть в кадре не меньше половины времени;\n"
    "- первая фраза — с перебивкой, если она про предмет (дом, товар, место), а не про человека;\n"
    "- layout \"full\" — на весь экран, когда фраза описывает то, что можно показать; \"top\" — сверху, "
    "когда человек объясняет, а картинка поясняет;\n"
    "- query — 2-4 слова на английском для фотостока: конкретный предмет из фразы, а не абстракция и не настроение "
    "(\"panoramic window\", а не \"large floor to ceiling windows morning view\");\n"
    "- карточка — только для числа, даты, цены, термина или перевода, до 5 слов, на языке ролика, редко (1-3 на ролик);\n"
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


def image_matches(path, query: str) -> bool | None:
    """Показывает найденное фото модели, которая видит: правда ли на нём то, что искали.
    None — проверить нечем (модели нет), тогда берём фото без проверки, как раньше."""
    if not available(OLLAMA_VISION_MODEL):
        return None
    data = ask_json(
        "Ты проверяешь фото для перебивки в рекламном ролике. Ответь, видно ли на фото то, что описано в запросе, "
        "как главный предмет кадра. Водяные знаки, коллажи, схемы и скриншоты — не подходят. "
        "Ответь JSON: {\"match\": true или false}.",
        f"Запрос: {query}", timeout=60, model=OLLAMA_VISION_MODEL,
        images=[base64.b64encode(open(path, "rb").read()).decode()],
    )
    return data.get("match") is True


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


# ---------- 4. Ключевые слова + эмодзи в субтитрах ----------

def emoji_list() -> list[str]:
    from config import BASE_DIR
    path = BASE_DIR / "emoji" / "list.txt"
    return [line.split()[0] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def keywords(lines: list[str]) -> list[tuple[int, str, str, str]]:
    """Важные и эмоциональные слова в строках субтитров. Возвращает [(номер строки, слово, эмодзи, эмоция)],
    эмоция — ключ subs.EMOTIONS или "" для обычного ключевого слова."""
    allowed = emoji_list()
    numbered = "\n".join(f"{i}: {t}" for i, t in enumerate(lines))
    data = ask_json(
        "Ты делаешь субтитры для Reels. В каждой второй-третьей строке выбери ОДНО самое важное слово (как написано "
        f"в строке) и подходящий эмодзи строго из списка: {' '.join(allowed)}. Не выбирай служебные слова. "
        "Отдельно отметь слова, которые несут сильную эмоцию, и укажи её: joy (радость, восторг, «круто», «ура»), "
        "surprise (удивление, шок, «вау», «представьте»), anger (злость, возмущение, «бесит»), "
        "sad (грусть, сожаление, потеря), love (любовь, нежность, «обожаю»). Эмоциональных слов немного — "
        "только где эмоция правда есть, обычно 1 на 5-8 строк. У обычного ключевого слова emotion = \"\". "
        "Ответь JSON: {\"items\": [{\"line\": номер, \"word\": \"слово\", \"emoji\": \"эмодзи\", \"emotion\": \"...\"}]}.",
        numbered[:6000],
    )
    result = []
    for it in data.get("items") or []:
        try:
            line, word, emoji = int(it["line"]), str(it["word"]).strip(), str(it.get("emoji", "")).strip()
        except (KeyError, TypeError, ValueError):
            continue
        emotion = it.get("emotion") if it.get("emotion") in subs.EMOTIONS else ""
        if 0 <= line < len(lines) and word:
            result.append((line, word, emoji if emoji in allowed else "", emotion))
    return result


# ---------- 5. Хук-заголовок, исправления, описание ----------

def hook_title(text: str) -> str:
    data = ask_json(
        "Придумай короткий цепляющий заголовок (до 6 слов) для первых 2 секунд вертикального ролика, на языке "
        "ролика. Без кавычек и хэштегов. Ответь JSON: {\"hook\": \"...\"}.", text[:4000])
    return str(data.get("hook") or "").strip()[:80]


def correct_words(text: str, dictionary: str) -> list[tuple[str, str]]:
    """Находит слова, которые распознались неправильно (имена, термины), по контексту и словарю."""
    data = ask_json(
        "Это автоматическая расшифровка речи (русский или казахский). Найди слова, которые явно распознаны неверно "
        "(перепутанные имена, названия, термины, казахские слова). Используй словарь правильных слов: "
        f"{dictionary or '—'}. Не исправляй стиль и пунктуацию, только явные ошибки распознавания. "
        "Ответь JSON: {\"fixes\": [[\"как распознано\", \"как правильно\"]]}. Если ошибок нет — пустой список.",
        text[:6000],
    )
    fixes = []
    for pair in data.get("fixes") or []:
        if isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) and x.strip() for x in pair):
            if pair[0].strip().lower() != pair[1].strip().lower():
                fixes.append((pair[0].strip(), pair[1].strip()))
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
