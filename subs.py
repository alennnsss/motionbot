"""Анимированные субтитры в формате ASS (их рисует ffmpeg через libass).

Анимации: pop (выпрыгивают), karaoke (подсветка текущего слова), typewriter (слова появляются по одному),
fade (плавно), none. Плюс ключевые слова цветом, хук-заголовок в начале ролика.
"""

import re

import styles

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
    "bold": ("🔥 Жирный жёлтый", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="yellow", sub_size="L",
                                     sub_style="caps", sub_anim="karaoke", sub_words=3, sub_pos="center")),
    "hormozi": ("💥 Блогер", dict(sub_font="Exo 2", sub_color="white", sub_hl_color="green", sub_size="XL",
                                   sub_style="caps", sub_anim="pop", sub_words=1, sub_pos="center")),
    # как у агентств: мелкий белый текст внизу, одно слово цветом бренда, без обводки-неона
    "clean": ("🏠 Чистый", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="#C8643C", sub_size="S",
                                sub_style="outline", sub_anim="fade", sub_words=4, sub_pos="bottom")),
    "minimal": ("🤍 Минимал", dict(sub_font="Golos", sub_color="white", sub_hl_color="white", sub_size="M",
                                   sub_style="outline", sub_anim="fade", sub_words=7, sub_pos="bottom")),
    "neon": ("🌈 Неон", dict(sub_font="Rubik", sub_color="cyan", sub_hl_color="pink", sub_size="L",
                             sub_style="outline", sub_anim="karaoke", sub_words=3, sub_pos="center")),
    "box": ("⬛ На плашке", dict(sub_font="Roboto", sub_color="white", sub_hl_color="yellow", sub_size="M",
                                 sub_style="box", sub_anim="typewriter", sub_words=3, sub_pos="bottom")),
    "story": ("✍️ Рукописный", dict(sub_font="Caveat", sub_color="white", sub_hl_color="orange", sub_size="XL",
                                    sub_style="outline", sub_anim="pop", sub_words=3, sub_pos="bottom")),
    "news": ("📰 Новости", dict(sub_font="Oswald", sub_color="yellow", sub_hl_color="white", sub_size="L",
                                sub_style="box", sub_anim="none", sub_words=7, sub_pos="bottom")),
    "itblog": ("💻 ИТ-блог", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="blue", sub_size="M",
                                 sub_style="outline", sub_anim="boxword", sub_words=3, sub_pos="bottom")),
    "accent": ("🔠 Акцент", dict(sub_font="Montserrat", sub_color="white", sub_hl_color="blue", sub_size="L",
                                sub_style="caps", sub_anim="duo", sub_words=2, sub_pos="center")),
    "premium": ("🤎 Премиум", dict(sub_font="Golos", sub_color="white", sub_hl_color="orange", sub_size="S",
                                  sub_style="outline", sub_anim="typewriter", sub_words=3, sub_pos="bottom")),
    "fun": ("🎉 Весёлый", dict(sub_font="Comfortaa", sub_color="white", sub_hl_color="pink", sub_size="L",
                               sub_style="caps", sub_anim="pop", sub_words=1, sub_pos="center")),
}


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


def build_lines(words: list, opt, start: float, end: float) -> list[list]:
    """Группирует слова в строки. Время сдвигается на start. Слово: [начало, конец, текст]."""
    words = [w for w in words if start - 0.05 <= w[0] < end]
    lines, chunk = [], []
    for w in words:
        if chunk and (len(chunk) >= opt.sub_words or w[0] - chunk[-1][1] > 0.7):
            lines.append(chunk)
            chunk = []
        chunk.append([w[0] - start, min(w[1], end) - start, w[2].strip()])
    if chunk:
        lines.append(chunk)
    return lines


def apply_word_fixes(lines: list[list], replacements: list):
    """«замени Маша на Магжан»: исправляем слова (без учёта регистра, знаки препинания сохраняем)."""
    for old, new in replacements:
        pattern = re.compile(re.escape(old), re.IGNORECASE)
        for line in lines:
            for w in line:
                w[2] = pattern.sub(new, w[2])


def write_ass(path, lines: list[list], opt, W: int, H: int, keywords: dict | None = None,
              hook_text: str = "", hook_dur: float = 2.5, cards: list | None = None) -> None:
    """keywords: {(номер строки, номер слова): True} — слова, которые красим акцентным цветом."""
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
    else:
        border = f"1,{2.2 * k:.1f},{1 * k:.1f}"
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
Style: Default,{font},{size:.0f},{primary},{accent},{outline_col},&H80000000,-1,0,0,0,100,100,0,0,{border},{align},{int(18 * k)},{int(18 * k)},{margin_v},1
Style: Box,{font},{size:.0f},{box_text},{box_text},{accent},&H00000000,-1,0,0,0,100,100,0,0,3,{4 * k:.0f},0,{align},{int(18 * k)},{int(18 * k)},{margin_v},1
Style: Card,{font},{size * 0.95:.0f},{box_text},{box_text},{accent},&H00000000,-1,0,0,0,100,100,0,0,3,{5 * k:.0f},0,8,{int(25 * k)},{int(25 * k)},{int(H * 0.1)},1
Style: Hook,{font},{size * 1.1:.0f},&H00FFFFFF,&H00FFFFFF,{accent.replace("&H00", "&H10")},&H00000000,-1,0,0,0,100,100,0,0,3,{6 * k:.0f},0,8,{int(25 * k)},{int(25 * k)},{int(18 * k)},1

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

    def word_text(li: int, wi: int, w: list, current: bool = False, hidden: bool = False) -> str:
        text = _clean(w[2].upper() if caps else w[2])
        if hidden:
            return "{\\alpha&HFF&}" + text + "{\\alpha&H00&}"
        if current:
            return "{\\c" + accent + "\\fscx112\\fscy112}" + text + "{\\c" + primary + "\\fscx100\\fscy100}"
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

    for li, line in enumerate(lines):
        line_start, line_end = line[0][0], line[-1][1]
        next_start = lines[li + 1][0][0] if li + 1 < len(lines) else line_end + 0.5
        line_end = max(line_end, min(next_start, line_end + 0.4))  # держим строку чуть дольше, без наложения

        if anim in ("karaoke", "typewriter", "boxword") and len(line) > 1:
            for wi, w in enumerate(line):
                t0 = line_start if wi == 0 else w[0]
                t1 = line[wi + 1][0] if wi + 1 < len(line) else line_end
                if anim == "karaoke":
                    parts = [word_text(li, j, x, current=(j == wi)) for j, x in enumerate(line)]
                elif anim == "typewriter":
                    parts = [word_text(li, j, x, hidden=(j > wi)) for j, x in enumerate(line)]
                else:  # boxword: вся строка + второй слой, где видна только плашка под текущим словом
                    parts = [word_text(li, j, x) for j, x in enumerate(line)]
                    box = ["{\\alpha&H00&}" + _clean(x[2].upper() if caps else x[2]) + "{\\alpha&HFF&}" if j == wi
                           else _clean(x[2].upper() if caps else x[2]) for j, x in enumerate(line)]
                    events.append((t0, t1, "Box", "{\\alpha&HFF&}" + " ".join(box), 1))
                events.append((t0, t1, "Default", " ".join(parts), 0))
            continue

        if anim == "duo" and len(line) > 1:  # маленькие слова сверху, последнее — крупно и цветом
            small = " ".join(word_text(li, j, x) for j, x in enumerate(line[:-1]))
            big = _clean(line[-1][2].upper())
            text = (f"{{\\fs{size * 0.55:.0f}}}" + small + f"\\N{{\\fs{size * 1.5:.0f}\\c{accent}}}" + big)
            events.append((line_start, line_end, "Default", effects["pop"] + text, 0))
            continue

        text = " ".join(word_text(li, j, x) for j, x in enumerate(line))
        if anim in ("karaoke", "boxword", "duo"):  # одно слово в строке — просто подсвечиваем его
            text = "{\\c" + accent + "}" + text
            if anim == "duo":
                text = f"{{\\fs{size * 1.5:.0f}}}" + text.upper()
        events.append((line_start, line_end, "Default", effects.get(anim, effects["pop"] if anim == "duo" else "") + text, 0))

    if hook_text:
        hook = _clean(hook_text.upper())
        events.append((0, hook_dur, "Hook", "{\\fad(100,200)\\fscx60\\fscy60\\t(0,150,\\fscx100\\fscy100)}" + hook, 2))

    for t0, t1, text in cards or []:  # инфо-карточка: короткий текст на плашке цвета акцента вверху кадра
        events.append((t0, t1, "Card", "{\\fad(120,150)\\fscx80\\fscy80\\t(0,150,\\fscx100\\fscy100)}" + _clean(text), 2))

    with open(path, "w", encoding="utf-8") as f:
        f.write(head)
        for t0, t1, style, text, layer in events:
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
