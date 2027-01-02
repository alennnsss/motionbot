"""Анимированные субтитры в формате ASS (их рисует ffmpeg через libass).

Каждое слово — отдельное событие на своём месте (_place). Анимации — ANIMATIONS, готовые стили — PRESETS.
Плюс ключевые слова цветом и крупные даты и цены. Заголовок и финальный слайд рисует titles.py.
Движения взяты из открытых pycaps (MIT) и HyperFrames (Apache-2.0) и переписаны на теги ASS.
"""

import re
import struct
from functools import lru_cache

from PIL import ImageFont

import styles
from config import FONTS_DIR

SUB_SIZES = {"S": 12, "M": 16, "L": 18, "XL": 22}  # размер при высоте кадра 288, дальше масштабируем
ANIMATION_NAMES = {  # подписи для кнопок и картинки-примера
    "clean": "✨ Проявляется по голосу", "pop": "🔥 Слово выпрыгивает", "fill": "🎤 Заливка по голосу",
    "slam": "💥 Одно огромное слово", "editorial": "✒️ Журнальный акцент", "weight": "🅱️ Жирнеет по голосу",
    "rise": "⬆️ Выезжает из-под линии", "blur": "🌫 Из размытия", "none": "Без анимации",
}
ANIMATIONS = list(ANIMATION_NAMES)


def _preset(font: str, hl: str, anim: str, size: str = "M", words: int = 4, style: str = "outline") -> dict:
    return dict(sub_font=font, sub_color="white", sub_hl_color=hl, sub_size=size, sub_style=style, sub_anim=anim,
                sub_words=words, sub_pos="bottom")


# Готовые стили одной кнопкой: (название, настройки). Клиент не любит фон и ореол под буквами — их нет нигде.
PRESETS = {
    "clean": ("✨ Чистый", _preset("Inter Tight", "#FFD24A", "clean")),
    "pop": ("🔥 Хайп", _preset("Montserrat Black", "yellow", "pop", "L", 3, "caps")),
    "fill": ("🎤 Караоке", _preset("Onest", "turquoise", "fill")),
    "slam": ("💥 Одно слово", _preset("Roboto Condensed Black", "yellow", "slam", "XL", 1, "caps")),
    "editorial": ("✒️ Журнальный", _preset("Inter Tight", "beige", "editorial")),
    "weight": ("🅱️ Тонкий и жирный", _preset("Inter Tight Light", "white", "weight")),
    "rise": ("⬆️ Подъём", _preset("Geologica", "gold", "rise", words=3)),
    "blur": ("🌫 Кино", _preset("Montserrat Medium", "lilac", "blur", words=3)),
}


# Эмоциональные слова: свой цвет и движение. Шаги: (с, по мс от момента, когда слово прозвучало, масштаб %)
EMOTIONS = {
    "joy": ("#FFD400", [(0, 120, 114), (120, 220, 106)]),  # радость — подпрыгивает
    "surprise": ("#FF8A00", [(0, 110, 115), (110, 260, 108)]),  # удивление — вырастает
    "anger": ("#FF3B30", [(0, 60, 112), (60, 120, 102), (120, 180, 112), (180, 240, 102), (240, 300, 107)]),  # злость — дрожит
    "sad": ("#6FB3FF", [(0, 700, 92)]),  # грусть — медленно сжимается
    "love": ("#FF5FA2", [(0, 120, 112), (120, 240, 102), (240, 360, 111), (360, 500, 105)]),  # любовь — бьётся как сердце
}
EMOTION_NAMES = {"joy": "радость", "surprise": "удивление", "anger": "злость", "sad": "грусть", "love": "любовь"}


def emotion_tags(emotion: str, offset_ms: int) -> str:
    """Теги ASS для эмоционального слова. offset_ms — когда слово звучит от начала события."""
    color, steps = EMOTIONS[emotion]
    tags = "\\c" + ass_color(color)
    return tags + "".join(f"\\t({offset_ms + a},{offset_ms + b},\\fscx{s}\\fscy{s})" for a, b, s in steps)


def edge(W: int, H: int, side: str) -> int:
    """Отступ субтитров от края в пикселях. В вертикальном ролике Instagram закрывает снизу около 35% кадра (ник, описание,
    кнопки) и сверху 14%, поэтому «снизу» — это над описанием, а не у самого края."""
    if H <= W * 1.5:
        return int(H * 45 / 288)
    return int(H * (0.35 if side == "bottom" else 0.156))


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
    if opt.sub_anim == "editorial":  # главное слово стоит отдельной строкой — лимит на всю группу мягче
        max_chars *= 1.5
    lines, chunk = [], []
    for w in words:
        width = sum(len(x[2]) + 1 for x in chunk) + len(w[2].strip())
        if chunk and (len(chunk) >= n or w[0] - chunk[-1][1] > 0.7 or width > max_chars
                      or chunk[-1][2].endswith((".", "!", "?", ",", ":", ";", "…"))):
            lines.append(chunk)
            chunk = []
        chunk.append([w[0] - start, min(w[1], end) - start, w[2].strip(), *w[3:]])  # w[3] — выделение из редактора
    if chunk:
        lines.append(chunk)
    return lines


def retime(lines: list[list], texts: list[str]) -> list[list]:
    """Переведённые строки на время исходных: слова делят время строки по длине (точного времени слов перевода нет)."""
    result = []
    for line, text in zip(lines, texts):
        words = text.split() or [w[2] for w in line]
        t0, t1 = line[0][0], line[-1][1]
        total, at = sum(len(w) + 1 for w in words), t0
        chunk = []
        for w in words:
            step = (t1 - t0) * (len(w) + 1) / total
            chunk.append([at, at + step, w])
            at += step
        result.append(chunk)
    return result


def edited_lines(rows: list, old: list[list]) -> list[list]:
    """Строки из редактора субтитров → слова со временем. rows: [{"i": номер строки в old или -1, "t0", "t1", "text",
    "marks": [номера выделенных слов]}]. Время строки не трогали и слов столько же — у слов остаётся время из речи."""
    result = []
    for r in sorted(rows, key=lambda r: float(r["t0"])):
        text, t0, t1 = str(r["text"]).split(), max(float(r["t0"]), 0), float(r["t1"])
        if result and t0 < result[-1][-1][1]:  # строки не накладываются: на экране видна одна
            t0 = result[-1][-1][1]
        if not text or not t1 - t0 >= 0.1:  # «not >=» отсекает и NaN
            continue
        i = r.get("i", -1)
        src = old[i] if isinstance(i, int) and 0 <= i < len(old) else []
        if len(src) == len(text) and abs(src[0][0] - t0) < 0.02 and abs(src[-1][1] - t1) < 0.02:
            line = [[w[0], w[1], word] for w, word in zip(src, text)]
        else:
            line = retime([[[t0, t1, ""]]], [" ".join(text)])[0]
        marks = r.get("marks") or []
        for j, w in enumerate(line):
            was = src[j][3] if len(src) == len(text) and len(src[j]) > 3 else ""
            w.append((was or True) if j in marks else "")  # эмоция от ИИ остаётся эмоцией
        result.append(line)
    return result


@lru_cache(maxsize=32)
def _font_k(font_name: str):
    """Шрифт PIL и множитель: ширина текста в пикселях libass = getlength(...) * k * размер.
    libass подгоняет под размер шрифта высоту usWinAscent + usWinDescent из таблицы OS/2, PIL — кегль, отсюда множитель."""
    file = next((f for _, n, f in styles.FONTS if n == font_name), "Montserrat.ttf")
    data = (FONTS_DIR / file).read_bytes()
    tables = {data[i:i + 4]: struct.unpack(">I", data[i + 8:i + 12])[0] for i in range(12, 12 + 16 * struct.unpack(">H", data[4:6])[0], 16)}
    units = struct.unpack(">H", data[tables[b"head"] + 18:tables[b"head"] + 20])[0]
    height = sum(struct.unpack(">HH", data[tables[b"OS/2"] + 74:tables[b"OS/2"] + 78]))
    return ImageFont.truetype(str(FONTS_DIR / file), 100), units / height / 100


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


def fix_text(text: str, replacements: list, tail: str = "") -> str:
    """Те же исправления слов для заголовка, финального слайда и карточек. Только целые слова: «он» не портит «они».
    tail — какое окончание можно оставить: «Магжон» → «Магжан» исправит и «Магжоном»."""
    for old, new in replacements:
        text = re.sub(rf"(?<!\w){re.escape(old.strip())}({tail})(?!\w)", lambda m: new + m.group(1), text, flags=re.IGNORECASE)
    return text


def apply_word_fixes(lines: list[list], replacements: list):
    """«замени Маша на Магжан»: исправляем слова (без учёта регистра, знаки препинания сохраняем).
    Исправление из нескольких слов («Си плюс плюс» → «C++») заменяет их подряд: первое слово получает новый текст
    и время до конца последнего, остальные убираются."""
    norm = lambda s: s.strip(" .,!?:;…«»\"()").lower()
    for old, new in replacements:
        want = [norm(t) for t in old.split()]
        if len(want) < 2:
            before = [w[2] for line in lines for w in line]
            for tail in ("", r"\w{1,3}") if len(old) >= 4 else ("",):  # точного слова нет — ищем его с окончанием
                for line in lines:
                    for w in line:
                        w[2] = fix_text(w[2], [(old, new)], tail)
                if [w[2] for line in lines for w in line] != before:
                    break
            continue
        flat, i, n = [w for line in lines for w in line], 0, len(want)
        while i + n <= len(flat):
            if [norm(w[2]) for w in flat[i:i + n]] != want:
                i += 1
                continue
            first, last = flat[i], flat[i + n - 1]
            tail = re.search(r"[.,!?:;…»\"]*$", last[2].strip()).group()
            first[2] = first[2][:len(first[2]) - len(first[2].lstrip())] + new + tail
            first[1] = last[1]
            for w in flat[i + 1:i + n]:
                w[2] = None
            i += n
        for line in lines:
            line[:] = [w for w in line if w[2] is not None]
    lines[:] = [line for line in lines if line]


def _place(words: list[str], rows: list[list[int]], fonts: list[str], sizes: list[float], spacing: float, W: int,
           top: float, left: float | None = None) -> list[tuple[float, float]]:
    """Центр каждого слова; left — строки от левого края, а не по центру. Слова рисуются по отдельности: одно может вырасти или сменить цвет, соседи не сдвинутся."""
    at = [(0.0, 0.0)] * len(words)
    for row in rows:
        widths = [text_width(words[i], fonts[i], sizes[i], spacing) for i in row]
        gap = text_width(" ", fonts[row[0]], sizes[row[0]], spacing)
        height = max(sizes[i] for i in row) * ROW_HEIGHT
        x = (W - sum(widths) - gap * (len(row) - 1)) / 2 if left is None else left
        for i, w in zip(row, widths):
            at[i] = (x + w / 2, top + height / 2)
            x += w + gap
        top += height
    return at


FACT_FPS = 30  # столько же кадров, сколько в готовом ролике


def fact_events(a: float, b: float, text: str, note: str, frames: list[str], font: str, accent: str,
                W: int, H: int) -> tuple[list[tuple], int]:
    """Дата, цена или название вверху кадра, без плашки: слова по очереди выезжают из-под невидимой линии, число набегает
    (frames — тексты по кадрам из slides.count_frames), под процентами заполняется шкала.
    Возвращает события и нижнюю границу блока. Движение — по событию на кадр: \\move в ASS только равномерный."""
    if font.endswith(("Medium", "Light")):
        font = "MB Montserrat"  # тонкие буквы на живом видео теряются
    bold = int(font in styles.BOLD)
    avail, top = W * 0.86, H * (0.14 if H > W * 1.5 else 0.075)
    words, note = _clean(text).split(), _clean(note)
    counted = [_clean(f).split() for f in frames]
    size = max(fit_size([" ".join(words)], font, H * 0.085, avail, headroom=1.0), H * 0.055)  # в одну строку, длинное — в две
    size = fit_size(words, font, size, avail, headroom=1.0)
    while len(_wrap(" ".join(words), font, size, avail)) > 2:
        size *= 0.94
    leave = b - 0.22  # с этого момента слова уезжают вверх
    events = []

    def rise(word: str, x: float, row_top: float, fs: float, face: str, begin: float, color: str, j: int | None = None):
        low, high = row_top + fs * ROW_HEIGHT, row_top - fs * 0.04
        y = row_top + fs * ROW_HEIGHT / 2
        step = 1 / FACT_FPS
        n_in = max(int(0.4 * FACT_FPS), len(counted) if j is not None else 0)
        shots = [(begin + i * step, begin + (i + 1) * step, fs * 1.1 * max(1 - (i + 1) / (0.4 * FACT_FPS), 0) ** 3,
                  counted[min(i, len(counted) - 1)][j] if j is not None and counted else word) for i in range(n_in)]
        shots = [s for s in shots if s[1] <= leave]
        shots.append((shots[-1][1] if shots else begin, leave, 0, word))
        n_out = round((b - leave) * FACT_FPS)
        step = (b - leave) / n_out
        shots += [(leave + i * step, leave + (i + 1) * step, -fs * 1.1 * ((i + 1) / n_out) ** 3, word) for i in range(n_out)]
        for t0, t1, dy, shown in shots:
            if t1 > t0:
                events.append((t0, t1, "Plate", f"{{\\an4\\pos({x:.0f},{y + dy:.1f})\\clip(0,{high:.0f},{W},{low:.0f})\\fn{face}"
                               f"\\b{bold if face == font else 0}\\fs{fs:.0f}\\c{color}}}{shown}", 3))

    j, y = 0, top
    for line in _wrap(" ".join(words), font, size, avail):
        x = (W - text_width(line, font, size)) / 2
        for word in line.split():
            rise(word, x, y, size, font, a + 0.07 * j, "&H00FFFFFF", j)
            x += text_width(word + " ", font, size)
            j += 1
        y += size * ROW_HEIGHT
    y += H * 0.014
    share = re.search(r"(?<![\d.,])(\d{1,3})(?:[.,]\d+)?\s*%", text)
    share = int(share.group(1)) if share and int(share.group(1)) <= 100 else None
    if share is not None:
        bw, bh = int(W * 0.6), max(int(H * 0.008), 3)
        bar = f"m 0 0 l {bw} 0 {bw} {bh} 0 {bh}"
        x, t0 = (W - bw) / 2, a + 0.12
        events.append((t0, b, "Plate", f"{{\\an7\\pos({x:.0f},{y:.0f})\\1a&HB0&\\c&H00FFFFFF\\fad(150,150)\\p1}}{bar}", 3))
        events.append((t0, b, "Plate", f"{{\\an7\\pos({x:.0f},{y:.0f})\\c{accent}\\fscx0\\t(0,700,0.4,\\fscx{share})\\fad(0,150)\\p1}}{bar}", 4))
        y += bh + H * 0.012
    if note:
        face, fs = "MB Montserrat Medium", H * 0.026
        fs *= min(avail / text_width(note, "MB Montserrat Medium", fs), 1)
        x = (W - text_width(note, face, fs)) / 2
        for i, word in enumerate(note.split()):
            rise(word, x, y, fs, face, a + 0.22 + 0.05 * i, "&H00FFFFFF")
            x += text_width(word + " ", face, fs)
        y += fs * ROW_HEIGHT
    return events, int(y)


SPLIT = 0.46  # картинка до этой доли кадра — «экран пополам» (titles.TOP_SHARE)
ROW_HEIGHT = 1.04  # высота строки в размерах шрифта
APPEAR = ("pop", "editorial", "rise", "blur")  # слово появляется, когда звучит; в остальных строка видна сразу
SERIF_FONT, SERIF_K = "MB Cormorant Italic", 2.1  # главное слово «журнального» стиля: шрифт и во сколько раз крупнее


def _weights(font: str) -> tuple[str, str]:
    """Тонкое и жирное начертание для «жирнеет по голосу»: пары есть у Montserrat и Inter Tight."""
    family = "MB Montserrat" if font.startswith("MB Montserrat") else "MB Inter Tight"
    return family + " Light", family + " Black"


def write_ass(path, lines: list[list], opt, W: int, H: int, keywords: dict | None = None,
              facts: list = (), skip_until: float = 0, blocked: list = ()) -> list[int]:
    """keywords: {(номер строки, номер слова): True или эмоция из EMOTIONS} — слова, которые красим акцентным
    цветом или анимируем по эмоции.
    facts: [(начало, конец, текст, пояснение, кадры счётчика)]. skip_until — до этого времени место занял заголовок.
    blocked: [(начало, конец, y)] — сверху до y картинка: субтитры сверху и в центре на это время уходят ниже. Возвращает нижнюю границу каждого факта в пикселях."""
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
    anim = opt.sub_anim if opt.sub_anim in ANIMATIONS else "clean"
    caps = opt.sub_style == "caps"
    # фона и размытого ореола нет: только контур по буквам, иначе белый текст пропадает на светлом кадре
    rim = "FFFFFF" if dark else "000000"
    border, edge_alpha = (1.5 * k, "00") if anim in ("pop", "slam") else (0.6 * k, "38")
    bold = -int(font in styles.BOLD)
    spacing = round((0.5 if caps and font.endswith("Light") else 0.1) * k, 1)  # тонкий капс с разрядкой читается лучше
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{size:.0f},{primary},{accent},&H{edge_alpha}{rim},&H90000000,{bold},0,0,0,100,100,{spacing},0,1,{border:.1f},0,5,0,0,0,1
Style: Plate,{font},{size:.0f},&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,{bold},0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events, bottoms = [], []
    for a, b, text, note, frames in facts:
        shown, bottom = fact_events(a, b, text, note, frames, font, accent, W, H)
        events += shown
        bottoms.append(bottom)
    blocked = [*blocked, *((f[0], f[1], y) for f, y in zip(facts, bottoms))]
    keywords = keywords or {}
    avail = W * 0.88
    for li, line in enumerate(lines):
        line_start, line_end = line[0][0], line[-1][1]
        if line_start < skip_until:
            continue
        next_start = lines[li + 1][0][0] if li + 1 < len(lines) else line_end + 0.5
        line_end = max(line_end, min(next_start, line_end + 0.4))  # держим строку чуть дольше, без наложения
        shown = [_clean(w[2].upper() if caps else w[2]) for w in line]
        # крупный размер: уменьшаем строку, если её самое длинное слово не влезает в кадр (запас — на рост слова)
        thin, fat = _weights(font)
        face = fat if anim == "weight" else font  # место держим под жирное слово, чтобы соседи не прыгали
        fs = fit_size(shown, face, size * (1.6 if anim == "slam" else 1), avail, spacing, 1.12)
        fonts, sizes = [face] * len(line), [fs] * len(line)
        big = None
        if anim == "editorial":  # главное слово: выбранное ИИ, иначе самое длинное; стоит своей строкой
            big = next((j for j in range(len(line)) if (li, j) in keywords), max(range(len(line)), key=lambda j: len(shown[j])))
            shown[big] = shown[big].strip(".,:;…").lower() if caps else shown[big].strip(".,:;…")
            fonts[big], sizes[big] = SERIF_FONT, fit_size([shown[big]], SERIF_FONT, fs * SERIF_K, avail, 0, 1.05)
        rows: list[list[int]] = [[]]
        for j in range(len(line)):
            width = sum(text_width(shown[i] + " ", fonts[i], sizes[i], spacing) for i in rows[-1])
            if rows[-1] and (big in (j, j - 1) or width + text_width(shown[j], fonts[j], sizes[j], spacing) > avail):
                rows.append([])
            rows[-1].append(j)
        height = sum(max(sizes[i] for i in row) * ROW_HEIGHT for row in rows)
        low = H - edge(W, H, "bottom") - height
        top = {"top": edge(W, H, "top"), "center": min((H - height) / 2, low)}.get(opt.sub_pos, low)
        under = max((y for a, b, y in blocked if a < line_end and b > line_start), default=0) + 6 * k
        if under > 6 * k and top < under:  # сразу под картинкой — лицо, поэтому верхние субтитры уходят вниз кадра
            # высокий блок не помещается между картинкой и описанием Instagram — на картинку всё равно не залезает
            top = min(under if opt.sub_pos == "center" else max(low, under), H - height)
        middle = (line_start + line_end) / 2
        if any(a <= middle < b and y >= int(H * SPLIT) for a, b, y in blocked):  # экран пополам: лицо съехало вниз, свободно только на стыке, над головой
            top = min(under, H - height)

        left = W * 0.08 if anim == "editorial" else None
        for j, (w, (x, y)) in enumerate(zip(line, _place(shown, rows, fonts, sizes, spacing, W, top, left))):
            begins = w[0] if anim in APPEAR and j else line_start
            on = max(int((w[0] - begins) * 1000), 0)  # когда слово звучит, от начала его события
            off = int(((line[j + 1][0] if j + 1 < len(line) else line_end) - begins) * 1000)
            last = j + 1 == len(line)
            key = keywords.get((li, j))
            if key is True and anim in ("pop", "fill", "weight"):  # тут цветом горит слово, которое звучит: второе цветное путает
                key = None
            place = f"\\pos({x:.0f},{y:.0f})"
            tags = f"\\fs{sizes[j]:.0f}" if abs(sizes[j] - size) > 0.5 else ""
            if key in EMOTIONS:
                tags += emotion_tags(key, 0 if anim == "weight" else on)  # у «жирнеет» звучащее слово — своё событие
            elif key or j == big:
                tags += f"\\c{accent}"
            if anim == "weight":  # тонкое → жирное, пока звучит → снова тонкое
                for a, b, name in ((0, on, thin), (on, off, fat), (off, None, thin)):
                    t0, t1 = begins + a / 1000, line_end if b is None or (last and name == fat) else begins + b / 1000
                    if t1 - t0 > 0.005 and not (last and b is None):
                        color = f"\\c{accent}" if name == fat and not key else ""
                        shift = tags if name == fat else re.sub(r"\\c&H\w+|\\t\(.*?\)", "", tags)
                        events.append((t0, t1, "Default", f"{{{place}\\fn{name}\\b0{shift}{color}}}{shown[j]}", 0))
                continue
            word = shown[j]
            if anim == "clean" and on:  # ещё не прозвучало — полупрозрачное; первое слово сразу яркое, иначе кадр строки пустой
                tags += f"\\1a&H90&\\3a&HB0&\\t({on},{on + 120},\\1a&H00&\\3a&H{edge_alpha}&)"
            elif anim == "pop":
                tags += "\\fscx70\\fscy70\\t(0,80,\\fscx108\\fscy108)\\t(80,150,\\fscx100\\fscy100)" if not key else ""
                if not key:
                    tags += f"\\c{accent}" + ("" if last else f"\\t({off},{off + 80},\\c{primary})")
            elif anim == "fill" and not key:  # заливка идёт по буквам, пока слово звучит
                spoken = max(min(int((w[1] - w[0]) * 100), (off - on) // 10), 8)
                tags += f"\\1c{accent}\\2c{primary}\\2a&H50&\\k{on // 10}}}{{\\kf{spoken}"
            elif anim == "slam":  # входы чередуются: удар из глубины, выезд снизу
                if li % 2:
                    place = f"\\move({x:.0f},{y + fs * 0.5:.0f},{x:.0f},{y:.0f},0,110)"
                    tags += "\\fad(60,0)"
                elif not key:
                    tags += "\\fscx135\\fscy135\\t(0,110,0.5,\\fscx100\\fscy100)"
                if not key and li % 4 == 2:  # акцент не на каждом слове
                    tags += f"\\c{accent}"
            elif anim == "editorial":
                tags += "\\fad(140,0)"
                if j == big:
                    tags += f"\\fn{SERIF_FONT}\\b0\\fsp0" + ("" if key in EMOTIONS else "\\fscx112\\fscy112\\t(0,420,0.4,\\fscx100\\fscy100)")
                else:
                    place = f"\\move({x:.0f},{y + fs * 0.2:.0f},{x:.0f},{y:.0f},0,160)"
            elif anim == "rise":  # маска по нижней линии строки: слово выходит из-под неё
                low = y + sizes[j] * 0.62
                place = f"\\move({x:.0f},{y + sizes[j] * 1.1:.0f},{x:.0f},{y:.0f},0,170)\\clip(0,0,{W},{low:.0f})"
            elif anim == "blur":  # контур появляется в конце: при нём libass размывает только обводку, а не буквы
                tags += f"\\bord0\\blur{0.9 * k * 2:.0f}\\fad(120,0)\\t(0,260,\\blur0)\\t(200,300,\\bord{border:.1f})"
            events.append((begins, line_end, "Default", "{" + place + tags + "}" + word, 0))

    with open(path, "w", encoding="utf-8") as f:
        f.write(head)
        for t0, t1, style, text, layer in events:
            f.write(f"Dialogue: {layer},{_time(t0)},{_time(t1)},{style},,0,0,0,,{text}\n")
    return bottoms
