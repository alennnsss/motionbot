"""Анимированные субтитры в формате ASS (их рисует ffmpeg через libass).

Анимации: pop (выпрыгивают), karaoke (подсветка текущего слова), typewriter (слова появляются по одному),
fade (плавно), none. Плюс ключевые слова цветом, хук-заголовок в начале ролика.
"""

import re
from functools import lru_cache

from PIL import ImageFont

import styles
from config import FONTS_DIR

SUB_SIZES = {"S": 11, "M": 14, "L": 18, "XL": 22}  # размер при высоте кадра 288, дальше масштабируем
ALIGN = {"bottom": 2, "center": 5, "top": 8}
ANIMATIONS = ["pop", "karaoke", "boxword", "duo", "typewriter", "slide", "bounce", "blur", "fade", "none"]
ANIMATION_NAMES = {  # подписи для кнопок и картинки-примера
    "pop": "💥 Выпрыгивают", "karaoke": "🎤 Караоке", "boxword": "🟦 Плашка на слове", "duo": "🔠 Акцент: большое слово",
    "typewriter": "⌨️ По одному слову", "slide": "⬆️ Выезжают снизу", "bounce": "🏀 Пружинка", "blur": "🌫 Из размытия",
    "fade": "✨ Плавно", "none": "Без анимации",
}

# Готовые стили одной кнопкой: (название, настройки)
PRESETS = {
    # три стиля по референсам агентств: без жирной обводки, мягкая тень, сдержанный синий акцент
    "reels": ("🎤 Как в Reels", dict(sub_font="Montserrat Medium", sub_color="white", sub_hl_color="#6E8BFF",
                                     sub_size="M", sub_style="outline", sub_anim="karaoke", sub_words=3, sub_pos="bottom")),
    "headline": ("🔠 Крупный акцент", dict(sub_font="Montserrat Medium", sub_color="white", sub_hl_color="#6E8BFF",
                                          sub_size="L", sub_style="outline", sub_anim="duo", sub_words=3, sub_pos="bottom")),
    "thin": ("🤍 Тонкий", dict(sub_font="Montserrat Light", sub_color="white", sub_hl_color="white", sub_size="M",
                              sub_style="caps", sub_anim="fade", sub_words=2, sub_pos="bottom")),
    "bold": ("🔥 Жирный жёлтый", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="yellow", sub_size="L",
                                     sub_style="caps", sub_anim="karaoke", sub_words=3, sub_pos="center")),
    "hormozi": ("💥 Блогер", dict(sub_font="Exo 2", sub_color="white", sub_hl_color="green", sub_size="XL",
                                   sub_style="caps", sub_anim="pop", sub_words=1, sub_pos="center")),
    # как у агентств: мелкий белый текст внизу, одно слово цветом бренда, без обводки-неона
    "clean": ("🏠 Чистый", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="#C8643C", sub_size="S",
                                sub_style="outline", sub_anim="fade", sub_words=4, sub_pos="bottom")),
    "minimal": ("🤍 Минимал", dict(sub_font="Golos", sub_color="white", sub_hl_color="white", sub_size="M",
                                   sub_style="outline", sub_anim="slide", sub_words=3, sub_pos="bottom")),
    "neon": ("🌈 Неон", dict(sub_font="Rubik", sub_color="cyan", sub_hl_color="pink", sub_size="L",
                             sub_style="outline", sub_anim="karaoke", sub_words=3, sub_pos="center")),
    "box": ("⬛ На плашке", dict(sub_font="Roboto", sub_color="white", sub_hl_color="yellow", sub_size="M",
                                 sub_style="box", sub_anim="typewriter", sub_words=3, sub_pos="bottom")),
    "story": ("✍️ Рукописный", dict(sub_font="Caveat", sub_color="white", sub_hl_color="orange", sub_size="XL",
                                    sub_style="outline", sub_anim="pop", sub_words=3, sub_pos="bottom")),
    "news": ("📰 Новости", dict(sub_font="Oswald", sub_color="yellow", sub_hl_color="white", sub_size="L",
                                sub_style="box", sub_anim="none", sub_words=4, sub_pos="bottom")),
    "itblog": ("💻 ИТ-блог", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="blue", sub_size="M",
                                 sub_style="outline", sub_anim="boxword", sub_words=3, sub_pos="bottom")),
    "accent": ("🔠 Акцент", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="blue", sub_size="L",
                                sub_style="caps", sub_anim="duo", sub_words=2, sub_pos="center")),
    "premium": ("🤎 Премиум", dict(sub_font="Golos", sub_color="white", sub_hl_color="orange", sub_size="S",
                                  sub_style="outline", sub_anim="typewriter", sub_words=3, sub_pos="bottom")),
    "fun": ("🎉 Весёлый", dict(sub_font="Comfortaa", sub_color="white", sub_hl_color="pink", sub_size="L",
                               sub_style="caps", sub_anim="pop", sub_words=1, sub_pos="center")),
}


# Эмоциональные слова: свой цвет и движение. Шаги: (с, по мс от момента, когда слово прозвучало, масштаб %)
EMOTIONS = {
    "joy": ("#FFD400", [(0, 120, 135), (120, 220, 115)]),  # радость — подпрыгивает
    "surprise": ("#FF8A00", [(0, 1, 50), (1, 110, 150), (110, 260, 120)]),  # удивление — резко вырастает
    "anger": ("#FF3B30", [(0, 60, 128), (60, 120, 108), (120, 180, 128), (180, 240, 108), (240, 300, 120)]),  # злость — дрожит
    "sad": ("#6FB3FF", [(0, 700, 90)]),  # грусть — медленно сжимается
    "love": ("#FF5FA2", [(0, 120, 125), (120, 240, 106), (240, 360, 122), (360, 500, 112)]),  # любовь — бьётся как сердце
}
EMOTION_NAMES = {"joy": "радость", "surprise": "удивление", "anger": "злость", "sad": "грусть", "love": "любовь"}


def emotion_tags(emotion: str, offset_ms: int | None, scale: bool = True) -> str:
    """Теги ASS для эмоционального слова. offset_ms — когда слово звучит от начала строки; None — уже прозвучало.
    scale=False — только цвет (на плашке увеличенное слово ломает её форму)."""
    color, steps = EMOTIONS[emotion]
    tags = "\\c" + ass_color(color)
    if not scale:
        return tags
    if offset_ms is None:  # слово уже было в прошлых кадрах строки — сразу конечный вид, без повтора анимации
        return tags + f"\\fscx{steps[-1][2]}\\fscy{steps[-1][2]}"
    return tags + "".join(f"\\t({offset_ms + a},{offset_ms + b},\\fscx{s}\\fscy{s})" for a, b, s in steps)


def ass_color(value: str, alpha: str = "00") -> str:
    h = styles.to_hex(value)
    return f"&H{alpha}{h[5:7]}{h[3:5]}{h[1:3]}"


def _time(t: float) -> str:
    t = max(t, 0)
    h, rest = divmod(t, 3600)
    m, s = divmod(rest, 60)
    return f"{int(h)}:{int(m):02}:{s:05.2f}"


def _clean(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\n", " ")


MAX_WORDS = 4  # в Reels строка — 1-4 коротких слова; целое предложение читать неудобно
MAX_CHARS = {"S": 26, "M": 22, "L": 16, "XL": 12}  # сколько букв влезает в одну строку 9:16 без переноса


def build_lines(words: list, opt, start: float, end: float) -> list[list]:
    """Группирует слова в строки. Время сдвигается на start. Слово: [начало, конец, текст].
    Новая строка: набралось sub_words слов (не больше 4), строка длиннее MAX_CHARS, пауза или конец фразы."""
    words = [w for w in words if start - 0.05 <= w[0] < end]
    n = max(1, min(opt.sub_words, MAX_WORDS))
    max_chars = MAX_CHARS.get(opt.sub_size, 22) * (0.85 if opt.sub_style == "caps" else 1)  # капс шире
    if opt.sub_anim == "duo":  # мелкие слова и крупное стоят в разных строках — лимит на всю группу мягче
        max_chars *= 1.7
    lines, chunk = [], []
    for w in words:
        width = sum(len(x[2]) + 1 for x in chunk) + len(w[2].strip())
        if chunk and (len(chunk) >= n or w[0] - chunk[-1][1] > 0.7 or width > max_chars
                      or chunk[-1][2].endswith((".", "!", "?", ",", ":", ";", "…"))):
            lines.append(chunk)
            chunk = []
        chunk.append([w[0] - start, min(w[1], end) - start, w[2].strip()])
    if chunk:
        lines.append(chunk)
    return lines


@lru_cache(maxsize=32)
def _font_k(font_name: str):
    """Шрифт PIL и множитель: ширина текста в пикселях libass = getlength(...) * k * размер.
    libass подгоняет высоту (подъём + спуск) под размер шрифта, PIL — кегль, отсюда множитель."""
    file = next((f for _, n, f in styles.FONTS if n == font_name), "Montserrat.ttf")
    font = ImageFont.truetype(str(FONTS_DIR / file), 100)
    return font, 1 / sum(font.getmetrics())


def text_width(text: str, font_name: str, size: float, spacing: float = 0) -> float:
    font, k = _font_k(font_name)
    return font.getlength(text) * k * size + spacing * len(text)


def fit_size(words: list[str], font_name: str, size: float, avail: float, spacing: float = 0,
             headroom: float = 1.15) -> float:
    """Размер, при котором самое длинное слово (с запасом на анимацию «подпрыгивания») влезает по ширине.
    Строку libass переносит сам, а одно слово не переносится — оно и вылезает за край."""
    widest = max((text_width(w, font_name, size, spacing) for w in words), default=0) * headroom
    return size if widest <= avail else size * avail / widest


def _wrap(text: str, font_name: str, size: float, avail: float) -> list[str]:
    lines = [""]
    for word in text.split():
        cand = (lines[-1] + " " + word).strip()
        if lines[-1] and text_width(cand, font_name, size) > avail:
            lines.append(word)
        else:
            lines[-1] = cand
    return lines


def plate(t0: float, t1: float, text: str, font_name: str, size: float, box_col: str, text_col: str,
          W: int, top: float, layer: int) -> list[tuple]:
    """Одна сплошная скруглённая плашка под весь текст (а не рваная полоса под каждой строкой) + текст на ней.
    Ширину считаем сами, поэтому плашка ровно по тексту и никогда не шире кадра."""
    avail = W * 0.82
    size = fit_size(text.split(), font_name, size, avail, headroom=1.0)
    pad_x, pad_y = size * 0.5, size * 0.28
    lines = _wrap(text, font_name, size, avail)
    bw = max(text_width(ln, font_name, size) for ln in lines) + 2 * pad_x
    bh = size * len(lines) + 2 * pad_y
    r = min(size * 0.35, bh / 2)
    x = (W - bw) / 2
    path = (f"m {r:.0f} 0 l {bw - r:.0f} 0 b {bw:.0f} 0 {bw:.0f} 0 {bw:.0f} {r:.0f} l {bw:.0f} {bh - r:.0f} "
            f"b {bw:.0f} {bh:.0f} {bw:.0f} {bh:.0f} {bw - r:.0f} {bh:.0f} l {r:.0f} {bh:.0f} "
            f"b 0 {bh:.0f} 0 {bh:.0f} 0 {bh - r:.0f} l 0 {r:.0f} b 0 0 0 0 {r:.0f} 0")
    rise = size * 0.4  # плашка выезжает чуть снизу и проявляется
    anim = "\\fad(150,150)"
    box = (f"{{\\an7\\move({x:.0f},{top + rise:.0f},{x:.0f},{top:.0f},0,200)\\bord0\\shad0\\c{box_col}{anim}\\p1}}"
           f"{path}")
    label = (f"{{\\an8\\move({W / 2:.0f},{top + pad_y + rise:.0f},{W / 2:.0f},{top + pad_y:.0f},0,200)"
             f"\\fs{size:.0f}\\bord0\\shad0\\c{text_col}{anim}}}" + "\\N".join(_clean(ln) for ln in lines))
    return [(t0, t1, "Plate", box, layer), (t0, t1, "Plate", label, layer + 1)]


def apply_word_fixes(lines: list[list], replacements: list):
    """«замени Маша на Магжан»: исправляем слова (без учёта регистра, знаки препинания сохраняем)."""
    for old, new in replacements:
        pattern = re.compile(re.escape(old), re.IGNORECASE)
        for line in lines:
            for w in line:
                w[2] = pattern.sub(new, w[2])


def write_ass(path, lines: list[list], opt, W: int, H: int, keywords: dict | None = None,
              hook_text: str = "", hook_dur: float = 2.5, cards: list | None = None) -> None:
    """keywords: {(номер строки, номер слова): True или эмоция из EMOTIONS} — слова, которые красим акцентным
    цветом или анимируем по эмоции."""
    k = H / 288
    size = SUB_SIZES.get(opt.sub_size, 14) * k
    try:
        primary = ass_color(opt.sub_color)
        dark = styles.is_dark(opt.sub_color)
    except ValueError:
        primary, dark = "&H00FFFFFF", False
    try:
        accent = ass_color(opt.sub_hl_color)
    except ValueError:
        accent = "&H0000E0FF"
    font = styles.FONT_NAMES.get(opt.sub_font, "MB Montserrat")
    outline_col = "&H00FFFFFF" if dark else "&H00000000"
    if opt.sub_style == "box":
        border = f"3,{6 * k:.0f},0"
        outline_col = "&H00262626"  # непрозрачная: иначе на стыках слов видны тёмные полосы
    else:  # без жёсткой обводки: размытый полупрозрачный ореол (см. \blur ниже), как в референсах
        border = f"1,{1.8 * k:.1f},0"
        outline_col = "&HB0FFFFFF" if dark else "&HA0000000"
    bold = "0" if font.endswith(("Medium", "Light")) else "-1"  # у этих файлов своя толщина, синтетический bold портит
    spacing = f"{(0.8 if opt.sub_style == 'caps' else 0.3) * k:.1f}"  # капс с разрядкой смотрится дороже
    margin_v = 0 if opt.sub_pos == "center" else int(45 * k)
    try:  # текст на плашке: тёмный на светлой (жёлтой, белой), белый на тёмной
        r, g, b = (int(styles.to_hex(opt.sub_hl_color)[i:i + 2], 16) for i in (1, 3, 5))
        box_text = "&H00111111" if 0.299 * r + 0.587 * g + 0.114 * b > 160 else "&H00FFFFFF"
    except ValueError:
        box_text = "&H00111111"
    align = ALIGN.get(opt.sub_pos, 2)

    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size:.0f},{primary},{accent},{outline_col},&H90000000,{bold},0,0,0,100,100,{spacing},0,{border},{align},{int(18 * k)},{int(18 * k)},{margin_v},1
Style: Box,{font},{size:.0f},{box_text},{box_text},{accent},&H00000000,{bold},0,0,0,100,100,0,0,3,{4 * k:.0f},0,{align},{int(18 * k)},{int(18 * k)},{margin_v},1
Style: Plate,{font},{size:.0f},{box_text},{box_text},&H00000000,&H00000000,{bold},0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    caps = opt.sub_style == "caps"
    keywords = keywords or {}
    anim = opt.sub_anim if opt.sub_anim in ANIMATIONS else "pop"
    # точка привязки строки (для анимаций с движением): по центру кадра, низ/центр/верх строки
    x0 = W // 2
    y0 = {2: H - margin_v, 5: H // 2, 8: margin_v}.get(align, H - margin_v)
    restore = "{\\c" + primary + "}"  # вместо {\r}: \r сбросил бы и анимацию всей строки

    def word_text(li: int, wi: int, w: list, current: bool = False, hidden: bool = False, t0: float = 0,
                  ahead: bool = False) -> str:
        """t0 — начало кадра субтитров (события): от него считаем, когда запустить анимацию эмоции."""
        text = _clean(w[2].upper() if caps else w[2])
        if hidden:
            return "{\\alpha&HFF&}" + text + "{\\alpha&H00&}"
        if ahead:  # ещё не прозвучало: серое (полупрозрачное), без ореола
            return "{\\1a&H90&\\3a&HFF&}" + text + "{\\1a&H00&\\3a&H" + outline_col[2:4] + "&}"
        emotion = keywords.get((li, wi))
        if emotion in EMOTIONS:
            offset = None if w[0] < t0 - 0.05 else int((w[0] - t0) * 1000)
            return "{" + emotion_tags(emotion, offset, opt.sub_style != "box") + "}" + text + "{\\c" + primary + "\\fscx100\\fscy100}"
        if current:
            return "{\\c" + accent + "}" + text + restore
        if (li, wi) in keywords:
            return "{\\c" + accent + "}" + text + restore
        return text

    effects = {
        "pop": "{\\fscx70\\fscy70\\t(0,120,\\fscx105\\fscy105)\\t(120,200,\\fscx100\\fscy100)}",
        "bounce": "{\\fscx30\\fscy30\\t(0,110,\\fscx118\\fscy118)\\t(110,190,\\fscx94\\fscy94)"
                  "\\t(190,250,\\fscx100\\fscy100)}",
        "fade": "{\\fad(150,100)}",
        "slide": f"{{\\move({x0},{y0 + 22 * k:.0f},{x0},{y0},0,180)\\fad(120,60)}}",
        "blur": "{\\blur14\\alpha&HFF&\\t(0,220,\\blur0\\alpha&H00&)}",
    }

    avail = W - 2 * int(18 * k)  # ширина кадра без полей стиля Default
    for li, line in enumerate(lines):
        line_start, line_end = line[0][0], line[-1][1]
        next_start = lines[li + 1][0][0] if li + 1 < len(lines) else line_end + 0.5
        line_end = max(line_end, min(next_start, line_end + 0.4))  # держим строку чуть дольше, без наложения
        # крупный размер: уменьшаем строку, если её самое длинное слово не влезает в кадр
        shown = [_clean(w[2].upper() if caps else w[2]) for w in line]
        emo = any(keywords.get((li, j)) in EMOTIONS for j in range(len(line)))
        fs = fit_size(shown, font, size, avail, float(spacing), 1.35 if emo else 1.15)
        fs_tag = f"{{\\fs{fs:.0f}}}" if fs < size - 0.5 else ""

        if anim in ("karaoke", "typewriter", "boxword") and len(line) > 1:
            for wi, w in enumerate(line):
                t0 = line_start if wi == 0 else w[0]
                t1 = line[wi + 1][0] if wi + 1 < len(line) else line_end
                if anim == "karaoke":
                    parts = [word_text(li, j, x, current=(j == wi), t0=t0, ahead=(j > wi)) for j, x in enumerate(line)]
                elif anim == "typewriter":
                    parts = [word_text(li, j, x, hidden=(j > wi), t0=t0) for j, x in enumerate(line)]
                else:  # boxword: вся строка + второй слой, где видна только плашка под текущим словом
                    parts = [word_text(li, j, x, t0=t0) for j, x in enumerate(line)]
                    box = ["{\\alpha&H00&}" + _clean(x[2].upper() if caps else x[2]) + "{\\alpha&HFF&}" if j == wi
                           else _clean(x[2].upper() if caps else x[2]) for j, x in enumerate(line)]
                    events.append((t0, t1, "Box", fs_tag + "{\\alpha&HFF&}" + " ".join(box), 1))
                events.append((t0, t1, "Default", fs_tag + " ".join(parts), 0))
            continue

        if anim == "duo" and len(line) > 1:  # маленькие слова сверху, последнее — крупно и цветом
            small = " ".join(_clean(x[2]) for x in line[:-1])
            big = _clean(line[-1][2].upper().strip(".,!?:;…"))
            big_fs = fit_size([big], "MB Oswald", size * 2.6, avail, 0, 1.05)
            text = (f"{{\\fs{fs * 0.8:.0f}\\c{accent}}}" + small
                    + f"\\N{{\\fnMB Oswald\\b1\\fsp0\\fs{big_fs:.0f}\\c{primary}}}" + big)
            events.append((line_start, line_end, "Default", effects["pop"] + text, 0))
            continue

        text = " ".join(word_text(li, j, x, t0=line_start) for j, x in enumerate(line))
        if anim in ("karaoke", "boxword", "duo") and keywords.get((li, 0)) not in EMOTIONS:  # одно слово — подсвечиваем
            text = "{\\c" + accent + "}" + text
            if anim == "duo":  # одно слово — сразу крупно, как вторая строка duo
                big = _clean(line[0][2].upper().strip(".,!?:;…"))
                big_fs = fit_size([big], "MB Oswald", size * 2.6, avail, 0, 1.05)
                text = f"{{\\fnMB Oswald\\b1\\fsp0\\fs{big_fs:.0f}\\c{primary}}}" + big
        events.append((line_start, line_end, "Default", fs_tag + effects.get(anim, effects["pop"] if anim == "duo" else "") + text, 0))

    # заголовок и инфо-карточки: сплошная скруглённая плашка цвета акцента, текст контрастный к ней
    if hook_text:
        events += plate(0, hook_dur, hook_text.upper(), font, size * 0.9, accent, box_text, W, H * 0.1, 2)
    for t0, t1, text in cards or []:
        events += plate(t0, t1, text, font, size * 0.75, accent, box_text, W, H * 0.1, 2)

    with open(path, "w", encoding="utf-8") as f:
        f.write(head)
        for t0, t1, style, text, layer in events:
            if style == "Default" and opt.sub_style != "box":  # плашку box не размываем
                text = f"{{\\blur{1.6 * k:.1f}}}" + text  # обводка размыта в мягкий ореол-тень
            f.write(f"Dialogue: {layer},{_time(t0)},{_time(t1)},{style},,0,0,0,,{text}\n")


def emoji_position(opt, W: int, H: int, esize: int) -> tuple[str, str]:
    """Где рисовать эмодзи: над строкой субтитров (координаты для overlay)."""
    k = H / 288
    size = SUB_SIZES.get(opt.sub_size, 14) * k
    if opt.sub_pos == "top":
        y = 45 * k + size * 1.4 + 10
    elif opt.sub_pos == "center":  # под строкой, чтобы не закрывать лицо
        y = H / 2 + size * 0.9 + 10
    else:
        y = H - 45 * k - size * 1.3 - esize - 10
    return "(W-w)/2", f"{y:.0f}"
