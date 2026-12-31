"""Заголовок в начале ролика (INTROS) и финальный слайд (OUTROS): по 15 анимированных вариантов.

Каждый вариант — функция (Scene) → draw(t): кадр RGBA в момент t. Заголовок рисуется с прозрачностью и ложится на живое
видео, финал непрозрачный. Приёмы (подъём слов, буквы-окна, шторки, круг, маркер, поиск, уведомление, рваная бумага)
взяты из открытого каталога HyperFrames (Apache-2.0) и переписаны на PIL: на сервере нет браузера."""

import hashlib
import math
import random
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

import styles
from config import CPU_THREADS, FFMPEG, FONTS_DIR
from photos import _cover, _rounded

FPS = 30
INTRO_SEC, OUTRO_SEC = 2.6, 3.2
BLACK, SEMI, COND = "InterTightBlack.ttf", "InterTight.ttf", "RobotoCondensedBlack.ttf"
WIDE, SERIF, HAND = "Geologica.ttf", "CormorantItalic.ttf", "Caveat.ttf"
WHITE, INK = "#FFFFFF", "#141414"

INTROS = {  # ключ: (название на кнопке, сколько фото нужно)
    "behind": ("Текст за человеком", 0), "photo_full": ("Фото на весь экран", 1), "photo_split": ("Фото сверху, ты снизу", 1),
    "photo_print": ("Снимок падает в кадр", 1), "photo_reel": ("Лента фото", 3), "iris": ("Фото в круге", 1),
    "cover": ("Обложка журнала", 0), "big_type": ("Крупный текст", 0), "search": ("Строка поиска", 0),
    "notify": ("Уведомление", 0), "marker": ("Маркер", 0), "chat": ("Сообщение", 0), "curtain": ("Шторки", 0),
    "letters": ("Видео в буквах", 0), "paper": ("Рваная бумага", 1),
}
OUTROS = {
    "freeze": ("Стоп-кадр", 0), "photo": ("Фото на весь экран", 1), "split": ("Фото и текст", 1),
    "shrink": ("Видео уходит в карточку", 0), "follow": ("Кнопка подписки", 0), "comment": ("Пишут комментарий", 0),
    "chat": ("Сообщение", 0), "grid": ("Кадры из ролика", 0), "big_type": ("Крупный текст", 0),
    "marquee": ("Бегущие строки", 0), "circle": ("Круг", 0), "curtain": ("Шторки", 0),
    "letters": ("Видео в буквах", 0), "marker": ("Маркер", 0), "card": ("Визитка", 0),
}
LOW = {"photo_print", "big_type", "paper"}  # длинный текст спускается до верхней строки субтитров размера XL
FULL_SCREEN = {"photo_full", "photo_reel", "iris", "curtain", "letters"}  # заголовки, которые закрывают весь кадр и субтитры


@dataclass
class Scene:
    W: int
    H: int
    text: str
    accent: str = "#FFD24A"
    bg: str = "#111111"
    photos: list = field(default_factory=list)  # картинки (Image); не хватает — берём кадры ролика
    frames: list = field(default_factory=list)  # кадры ролика (Image), последний — самый поздний
    logo: Image.Image | None = None
    head: float = 0.3  # где начинается голова человека, доля высоты (для «текст за человеком»)

    def pic(self, i: int, w: float, h: float) -> Image.Image:
        have = self.photos or self.frames
        return _cover(have[i % len(have)].convert("RGBA"), int(w), int(h))

    @property
    def last(self) -> Image.Image:
        return _cover(self.frames[-1].convert("RGBA"), self.W, self.H)

    @property
    def low(self) -> float:
        """Ниже этой доли высоты текст не ставим: в вертикальном ролике там описание, ник и кнопки Instagram."""
        return 0.64 if self.H > self.W * 1.5 else 0.8

    @property
    def middle(self) -> float:
        """Середина той части кадра, которую не закрывает Instagram (14–64%)."""
        return self.H * (0.41 if self.low < 0.8 else 0.5)

    @property
    def unit(self) -> int:
        return min(self.W, self.H)

    @property
    def kk(self) -> bool:
        return bool(re.search("[әғқңөұүһі]", self.text.lower()))


def pick(kind: dict, style: str, text: str, skip: tuple = ()) -> str:
    """Выбранный вариант; «auto» — по тексту: у разных роликов разные, у одного ролика при правках не скачет."""
    if style in kind and style not in skip:
        return style
    keys = [k for k in kind if k not in skip]
    return keys[int(hashlib.md5(text.encode()).hexdigest(), 16) % len(keys)]


# ---------- движение и цвет ----------

def _x(t: float, a: float, d: float) -> float:
    return min(max((t - a) / d, 0), 1)


def ease(t: float, a: float, d: float) -> float:
    """0 → 1: быстро, потом мягко тормозит."""
    return 1 - (1 - _x(t, a, d)) ** 3


def leave(t: float, a: float, d: float) -> float:
    """0 → 1: разгоняется (уход из кадра)."""
    return _x(t, a, d) ** 3


def back(t: float, a: float, d: float) -> float:
    """0 → 1 с небольшим перелётом."""
    x = _x(t, a, d) - 1
    return 1 + x * x * (2.4 * x + 1.4)


def light(color: str) -> bool:
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.299 * r + 0.587 * g + 0.114 * b > 150


def on(color: str) -> str:
    """Цвет текста, который читается на этом фоне."""
    return INK if light(color) else WHITE


def seen(sc: Scene) -> str:
    """Акцент, который виден на фоне финального слайда; иначе — цвет обычного текста."""
    return sc.accent if light(sc.accent) != light(sc.bg) else on(sc.bg)


# ---------- рисование ----------

def put(canvas: Image.Image, img: Image.Image, x: float, y: float, alpha: float = 1, scale: float = 1, angle: float = 0):
    """Слой на холст: x, y — левый верхний угол до масштаба, масштаб и поворот — вокруг центра. За край можно."""
    if alpha <= 0.004 or scale <= 0.01:
        return
    if scale != 1 or angle:
        cx, cy = x + img.width / 2, y + img.height / 2
        if scale != 1:
            img = img.resize((max(round(img.width * scale), 1), max(round(img.height * scale), 1)), Image.BILINEAR)
        if angle:
            img = img.rotate(angle, Image.BICUBIC, expand=True)
        x, y = cx - img.width / 2, cy - img.height / 2
    x, y = round(x), round(y)
    box = (max(-x, 0), max(-y, 0), min(img.width, canvas.width - x), min(img.height, canvas.height - y))
    if box[0] >= box[2] or box[1] >= box[3]:
        return
    img = img.crop(box)
    if alpha < 1:
        img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
    canvas.alpha_composite(img, (x + box[0], y + box[1]))


def blank(w: float, h: float, color: str | None = None) -> Image.Image:
    return Image.new("RGBA", (max(int(w), 1), max(int(h), 1)), color or (0, 0, 0, 0))


def tint(w: int, h: int, alpha: float) -> Image.Image:
    return Image.new("RGBA", (w, h), (0, 0, 0, int(255 * alpha)))


def shade(w: int, h: int, alpha: float, up: bool = False) -> Image.Image:
    """Мягкое затемнение к низу (up — к верху): белый текст читается на любом фото."""
    ramp = Image.linear_gradient("L").resize((w, h)).point(lambda v: int(v * alpha))
    img = blank(w, h, "#000000")
    img.putalpha(ramp.transpose(Image.FLIP_TOP_BOTTOM) if up else ramp)
    return img


def box(w: float, h: float, r: float, color: str) -> Image.Image:
    return _rounded(blank(w, h, color), int(r))


def shadow(img: Image.Image, blur: int, alpha: float = 0.4) -> Image.Image:
    """Слой с мягкой тенью; картинка внутри сдвинута на 2 * blur от края."""
    pad = blur * 2
    out = blank(img.width + 2 * pad, img.height + 2 * pad)
    out.paste((0, 0, 0, int(255 * alpha)), (pad, pad + pad // 4), img.getchannel("A"))
    out = out.filter(ImageFilter.GaussianBlur(blur / 2))
    out.alpha_composite(img, (pad, pad))
    return out


def zoomed(img: Image.Image, k: float) -> Image.Image:
    """Медленный наезд без дрожания (дробная рамка)."""
    w, h = img.width / k, img.height / k
    x, y = (img.width - w) / 2, (img.height - h) / 2
    return img.resize(img.size, Image.BILINEAR, box=(x, y, x + w, y + h))


def avatar(sc: Scene, size: int) -> Image.Image:
    if sc.logo:
        img = blank(size, size, WHITE)
        logo = sc.logo.convert("RGBA")
        logo.thumbnail((int(size * 0.72), int(size * 0.72)))
        img.alpha_composite(logo, ((size - logo.width) // 2, (size - logo.height) // 2))
    else:
        img = _cover(sc.frames[len(sc.frames) // 2].convert("RGBA"), size, size)
    return _rounded(img, size // 2)


def ui_font(size: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS_DIR / SEMI), int(size))


def chunks(text: str) -> list[str]:
    """Куски, которые нельзя рвать переносом: предлоги и короткие слова держатся за следующее."""
    out, glue = [], ""
    for word in text.split():
        if len(word.strip("«»\"(")) <= 2 and word[-1].isalpha():
            glue += word + " "
        else:
            out.append(glue + word)
            glue = ""
    return out + [glue.strip()] if glue else out


class Text:
    """Текст, вписанный в рамку w×h (не крупнее size): каждое слово — отдельный слой, чтобы двигать по одному."""

    def __init__(self, text: str, file: str, w: float, h: float, size: float, color: str, accent: str = "",
                 align: str = "left", lh: float = 1.1):
        size = max(int(min(size, h / lh)), 10)
        while True:
            font = ImageFont.truetype(str(FONTS_DIR / file), size)
            rows = [[]]
            for part in chunks(text):
                if rows[-1] and font.getlength(" ".join([*rows[-1], part])) > w:
                    rows.append([])
                rows[-1] += part.split()
            widths = [font.getlength(" ".join(r)) for r in rows]
            if (max(widths) <= w and len(rows) * lh * size <= h) or size <= 10:
                break
            size = max(int(size * 0.94), 10)
        self.size, self.font, self.line_h = size, font, lh * size
        self.w, self.h = max(widths), len(rows) * self.line_h
        self.rows = [" ".join(r) for r in rows]
        flat = text.split()
        big = max(range(len(flat)), key=lambda i: len(flat[i].strip(".,!?…"))) if accent and len(flat) > 1 else -1
        self.words, self.row_x, n, p = [], [], 0, int(size * 0.3)  # p — запас, чтобы не срезать хвосты курсива
        for i, (row, rw) in enumerate(zip(rows, widths)):
            x = (self.w - rw) / 2 if align == "center" else 0
            self.row_x.append((x, rw))
            for word in row:
                img = blank(font.getlength(word) + 2 * p, self.line_h + 2 * p)
                ImageDraw.Draw(img).text((p, p + self.line_h * 0.78), word, font=font, anchor="ls",
                                         fill=accent if n == big else color)
                self.words.append((img, x - p, i * self.line_h - p, i))
                x += font.getlength(word + " ")
                n += 1

    def rise(self, c: Image.Image, x: float, y: float, t: float, start: float = 0, step: float = 0.05, alpha: float = 1):
        for n, (img, wx, wy, _) in enumerate(self.words):
            p = ease(t, start + n * step, 0.45)
            put(c, img, x + wx, y + wy + (1 - p) * self.size * 0.6, p * alpha)

    def still(self) -> Image.Image:
        """Весь текст одним слоем с полями size * 0.3."""
        p = int(self.size * 0.3)
        img = blank(self.w + 2 * p, self.h + 2 * p)
        for layer, x, y, _ in self.words:
            put(img, layer, x + p, y + p)
        return img


def type_rows(d: ImageDraw.ImageDraw, tx: Text, x: float, y: float, share: float) -> tuple[float, float]:
    """Печатает долю share текста; возвращает место курсора."""
    left, at = round(sum(len(r) for r in tx.rows) * share), (x, y)
    for i, row in enumerate(tx.rows):
        part, left = row[:left], max(left - len(row), 0)
        if part:
            d.text((x, y + (i + 0.78) * tx.line_h), part, font=tx.font, fill=INK, anchor="ls")
            at = (x + tx.font.getlength(part), y + i * tx.line_h)
    return at


def full_lines(sc: Scene, w: float, h: float, colors: tuple[str, str]) -> list[tuple[Image.Image, Text]]:
    """Строки по 1-2 слова, каждая растянута на всю ширину w; все вместе не выше h."""
    words, rows = chunks(sc.text.upper()), [""]
    limit = max(10, max(len(x) for x in words))
    for word in words:
        if rows[-1] and len(rows[-1]) + 1 + len(word) > limit:
            rows.append(word)
        else:
            rows[-1] = f"{rows[-1]} {word}".strip()
    wide = ImageFont.truetype(str(FONTS_DIR / COND), 100)
    sizes = [min(100 * w / wide.getlength(row), h * 0.45) for row in rows]
    k = min(h / (0.98 * sum(sizes)), 1)
    lines = [Text(row, COND, w * 2, h * 2, size * k * 0.995, colors[i % 2], lh=0.98) for i, (row, size) in enumerate(zip(rows, sizes))]
    return [(ln.still(), ln) for ln in lines]


# ---------- начальные заголовки ----------

def i_behind(sc: Scene):
    top, bottom = sc.H * 0.07, max(sc.head, 0.24) * sc.H
    tx = Text(sc.text.upper(), COND, sc.W * 0.92, max(bottom - top, sc.H * 0.17) * 1.12, sc.unit * 0.34, WHITE, sc.accent, "center", 0.96)
    y, dark = max(top, bottom + tx.line_h * 0.3 - tx.h), shade(sc.W, int(sc.H * 0.6), 0.6, up=True)

    def draw(t):
        c, a = blank(sc.W, sc.H), 1 - leave(t, INTRO_SEC - 0.35, 0.35)
        put(c, dark, 0, 0, a)
        for n, (img, x, wy, _) in enumerate(tx.words):
            p = ease(t, n * 0.07, 0.5)
            put(c, img, (sc.W - tx.w) / 2 + x, y + wy + (1 - p) * tx.size * 0.5, (0.35 + 0.65 * p) * a)
        return c
    return draw


def _photo_text(sc: Scene):
    """Фото на весь кадр с наездом, текст внизу слева — общая основа для нескольких вариантов."""
    photo, dark = sc.pic(0, sc.W, sc.H), shade(sc.W, sc.H, 0.85)
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * 0.34, sc.unit * 0.15, WHITE, sc.accent)

    def draw(t, dur):
        c = zoomed(photo, 1 + 0.09 * t / dur)
        c.alpha_composite(dark)
        tx.rise(c, sc.W * 0.08, sc.H * sc.low - tx.h, t, 0.05)
        return c
    return draw


def i_photo_full(sc: Scene):
    base = _photo_text(sc)

    def draw(t):
        c = blank(sc.W, sc.H)
        put(c, base(t, INTRO_SEC), 0, -sc.H * leave(t, INTRO_SEC - 0.4, 0.38))
        return c
    return draw


def i_iris(sc: Scene):
    base, far = _photo_text(sc), math.hypot(sc.W, sc.H) * 0.56

    def draw(t):
        c, p = base(t, INTRO_SEC), _x(t, INTRO_SEC - 0.75, 0.7)
        if p > 0:
            r, hole = far * p * p * (3 - 2 * p), Image.new("L", (sc.W, sc.H), 255)
            ImageDraw.Draw(hole).ellipse((sc.W / 2 - r, sc.H * 0.45 - r, sc.W / 2 + r, sc.H * 0.45 + r), fill=0)
            c.putalpha(hole)
        return c
    return draw


TOP_SHARE = 0.46  # высота фото сверху, как у перебивок «top» в editor


def i_photo_split(sc: Scene):
    h = int(sc.H * TOP_SHARE) // 2 * 2
    pic, dark = sc.pic(0, sc.W, h), shade(sc.W, h, 0.85)
    tx = Text(sc.text, BLACK, sc.W * 0.86, h * 0.55, sc.unit * 0.13, WHITE, sc.accent)

    def draw(t):
        c, part = blank(sc.W, sc.H), zoomed(pic, 1 + 0.08 * t / INTRO_SEC)
        part.alpha_composite(dark)
        tx.rise(part, sc.W * 0.07, h * 0.93 - tx.h, t, 0.1)
        put(c, part, 0, -h * leave(t, INTRO_SEC - 0.35, 0.33))
        return c
    return draw


def i_photo_print(sc: Scene):
    tall = sc.low < 0.8
    w, h = int(sc.unit * 0.62), int(sc.H * (0.3 if tall else 0.38))
    card = blank(w + 28, h + 28, WHITE)
    card.alpha_composite(sc.pic(0, w, h), (14, 14))
    card, dim = shadow(card, 24), tint(sc.W, sc.H, 0.5)
    tx = Text(sc.text, BLACK, sc.W * 0.86, sc.H * (0.14 if tall else 0.19), sc.unit * 0.12, WHITE, sc.accent, "center")

    def draw(t):
        c, p, out = blank(sc.W, sc.H), back(t, 0, 0.5), leave(t, INTRO_SEC - 0.4, 0.38)
        put(c, dim, 0, 0, 1 - out)
        put(c, card, (sc.W - card.width) / 2, sc.H * 0.08 - 48 - out * sc.H * 0.8, min(t * 8 + 0.3, 1), 1.35 - 0.35 * p, -9 + 5 * p)
        tx.rise(c, (sc.W - tx.w) / 2, sc.H * (0.4 if tall else 0.51), t, 0.2, alpha=1 - out)
        return c
    return draw


def i_photo_reel(sc: Scene):
    n, gap = 3 if sc.H >= sc.W else 5, 10
    cw, ch = (sc.W - gap * (n + 1)) // n, int(sc.H * 0.36)
    step = ch + gap
    per = math.ceil(sc.H / step) + 1
    cols = []
    for i in range(n):
        cols.append(blank(cw, step * per))
        for j in range(per):
            put(cols[-1], _rounded(sc.pic(i + j * 2, cw, ch), 18), 0, j * step)
    dim = tint(sc.W, sc.H, 0.5)
    tx = Text(sc.text, BLACK, sc.W * 0.86, sc.H * 0.4, sc.unit * 0.16, WHITE, sc.accent, "center")

    def draw(t):
        c, p, out = blank(sc.W, sc.H, INK), ease(t, 0, INTRO_SEC), leave(t, INTRO_SEC - 0.35, 0.33)
        for i, col in enumerate(cols):
            put(c, col, gap + i * (cw + gap), -(step * per - sc.H) * (p if i % 2 else 1 - p))
        c.alpha_composite(dim)
        tx.rise(c, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t, 0.05)
        c.putalpha(int(255 * (1 - out)))
        return c
    return draw


def i_cover(sc: Scene):
    first, _, rest = sc.text.partition(" ")
    if len(first) < 4 and rest:  # «3 ошибки…»: одинокая цифра на обложке смотрится случайной
        second, _, rest = rest.partition(" ")
        first = f"{first} {second}"
    head = Text(first, SERIF, sc.W * 0.84, sc.H * 0.2, sc.W * 0.6, WHITE, align="center", lh=1.0)
    tail = Text(rest, SEMI, sc.W * 0.8, sc.H * 0.13, sc.unit * 0.075, WHITE, sc.accent, "center") if rest else None
    m, dark = int(sc.unit * 0.045), shade(sc.W, int(sc.H * 0.55), 0.65, up=True)

    def draw(t):
        c, p, a = blank(sc.W, sc.H), ease(t, 0, 0.8), 1 - leave(t, INTRO_SEC - 0.35, 0.33)
        put(c, dark, 0, 0, a)
        frame, x1, y1 = blank(sc.W, sc.H), sc.W - m, sc.H - m
        d = ImageDraw.Draw(frame)  # рамка рисуется из двух углов навстречу
        for line in ((m, m, m + (x1 - m) * p, m), (m, m, m, m + (y1 - m) * p), (x1 - (x1 - m) * p, y1, x1, y1), (x1, y1 - (y1 - m) * p, x1, y1)):
            d.line(line, WHITE, 3)
        put(c, frame, 0, 0, a)
        head.rise(c, (sc.W - head.w) / 2, sc.H * 0.09, t, -0.1, alpha=a)
        if tail:
            tail.rise(c, (sc.W - tail.w) / 2, sc.H * 0.1 + head.h, t, 0.25, alpha=a)
        return c
    return draw


def _slam(c, lines, sc, t, y, out=0.0):
    """Строки по очереди бьют в кадр; out — разъезжаются в стороны."""
    for i, (img, line) in enumerate(lines):
        pad, p = (img.width - line.w) / 2, ease(t, i * 0.09, 0.3)
        if t >= i * 0.09:
            put(c, img, (sc.W - line.w) / 2 - pad + (1 if i % 2 else -1) * out * sc.W * 1.1, y - pad, 0.2 + 0.8 * p, 1.3 - 0.3 * p)
        y += line.h


def i_big_type(sc: Scene):
    tall = sc.low < 0.8  # в вертикальном кадре под заголовком стоят субтитры
    lines, dim = full_lines(sc, sc.W * 0.88, sc.H * (0.34 if tall else 0.46), (WHITE, sc.accent)), tint(sc.W, sc.H, 0.5)
    y0 = sc.H * (0.34 if tall else 0.42) - sum(ln.h for _, ln in lines) / 2

    def draw(t):
        c, out = blank(sc.W, sc.H), leave(t, INTRO_SEC - 0.4, 0.38)
        put(c, dim, 0, 0, 1 - out)
        _slam(c, lines, sc, t, y0, out)
        return c
    return draw


def i_search(sc: Scene):
    u = sc.unit
    tx = Text(sc.text, SEMI, sc.W * 0.88 - u * 0.2, sc.H * 0.2, u * 0.066, INK, lh=1.25)
    w, h = int(sc.W * 0.88), int(tx.h + u * 0.09)
    bar, pad = shadow(box(w, h, min(h / 2, u * 0.075), WHITE), 22), 44
    d, x, y, r = ImageDraw.Draw(bar), pad + u * 0.07, pad + h / 2 - u * 0.006, u * 0.021  # лупа
    d.ellipse((x - r, y - r, x + r, y + r), outline="#8A8F98", width=6)
    d.line((x + r * 0.75, y + r * 0.75, x + r * 1.7, y + r * 1.7), "#8A8F98", 7)

    def draw(t):
        c, card, out = blank(sc.W, sc.H), bar.copy(), leave(t, INTRO_SEC - 0.3, 0.28)
        pen = ImageDraw.Draw(card)
        cx, cy = type_rows(pen, tx, pad + u * 0.13, pad + u * 0.045, _x(t, 0.1, 1.2))
        if t < 1.4 or int(t * 3) % 2:
            pen.line((cx + 4, cy + tx.line_h * 0.12, cx + 4, cy + tx.line_h * 0.9), "#2F6BFF", 4)
        put(c, card, (sc.W - card.width) / 2, sc.H * 0.15 - pad - out * sc.H * 0.4, min(0.4 + t * 5, 1) * (1 - out), 0.85 + 0.15 * back(t, 0, 0.4))
        return c
    return draw


def i_notify(sc: Scene):
    u = sc.unit
    icon = int(u * 0.13)
    tx = Text(sc.text, SEMI, sc.W * 0.9 - icon - u * 0.13, sc.H * 0.2, u * 0.062, INK, lh=1.2)
    w, h = int(sc.W * 0.9), int(max(tx.h + u * 0.125, icon + u * 0.08))
    card = box(w, h, u * 0.055, "#F4F4F6")
    card.alpha_composite(avatar(sc, icon) if sc.logo else _rounded(sc.pic(0, icon, icon), icon // 4), (int(u * 0.04), (h - icon) // 2))
    ImageDraw.Draw(card).text((icon + u * 0.075, u * 0.03), "Қазір" if sc.kk else "Сейчас", font=ui_font(u * 0.036), fill="#8A8F98")
    still = tx.still()
    put(card, still, icon + u * 0.075 - int(tx.size * 0.3), u * 0.08 - int(tx.size * 0.3))
    card = shadow(card, 26)

    def draw(t):
        c, p, out = blank(sc.W, sc.H), back(t, -0.12, 0.55), leave(t, INTRO_SEC - 0.35, 0.33)
        put(c, card, (sc.W - card.width) / 2, sc.H * 0.13 - 52 - (1 - p + out) * sc.H * 0.4)
        return c
    return draw


def _marker(tx: Text, color: str, seed: str) -> list[Image.Image]:
    """Полосы маркера под каждой строкой: неровные концы, лёгкий наклон."""
    rnd, out, p = random.Random(seed), [], tx.size * 0.22
    for _, w in tx.row_x:
        img = blank(w + 2 * p, tx.line_h * 0.98)
        h, j = img.height, [rnd.uniform(0, tx.line_h * 0.09) for _ in range(6)]
        ImageDraw.Draw(img).polygon([(j[0], j[1]), (img.width - j[2], j[3] * 0.6), (img.width, h - j[4]), (j[5], h)], fill=color)
        out.append(img)
    return out


def _marked(c, tx, strokes, x0, y0, t, out=0.0):
    """Маркер проводит строку слева направо, текст открывается вместе с ним; out — стирается туда же."""
    p = tx.size * 0.22
    for i, (stroke, (rx, _)) in enumerate(zip(strokes, tx.row_x)):
        layer = stroke.copy()
        for img, wx, wy, row in tx.words:
            if row == i:
                put(layer, img, wx - rx + p, wy - i * tx.line_h)
        a, b = int(stroke.width * out), int(stroke.width * ease(t, i * 0.16 - 0.1, 0.45))
        if b > a:
            put(c, layer.crop((a, 0, b, layer.height)), x0 + rx - p + a, y0 + i * tx.line_h)


def i_marker(sc: Scene):
    tx = Text(sc.text, BLACK, sc.W * 0.82, sc.H * 0.3, sc.unit * 0.13, on(sc.accent), align="center", lh=1.22)
    strokes = _marker(tx, sc.accent, sc.text)

    def draw(t):
        c = blank(sc.W, sc.H)
        _marked(c, tx, strokes, (sc.W - tx.w) / 2, sc.H * 0.13, t, leave(t, INTRO_SEC - 0.35, 0.33))
        return c
    return draw


def _bubble(sc: Scene, size: float) -> Image.Image:
    tx = Text(sc.text, SEMI, sc.W * 0.64, sc.H * 0.24, size, INK, lh=1.22)
    p = tx.size * 0.6
    img = box(tx.w + 2 * p, tx.h + 1.3 * p, tx.size * 0.75, WHITE)
    ImageDraw.Draw(img).rectangle((0, img.height - tx.size * 0.8, tx.size * 0.8, img.height), fill=WHITE)  # хвостик
    put(img, tx.still(), p - int(tx.size * 0.3), 0.65 * p - int(tx.size * 0.3))
    return img


def _dots(c, x, y, r, t):
    d = ImageDraw.Draw(c)
    for i in range(3):
        up = r * (0.3 + 0.3 * math.sin(t * 12 - i * 0.9))
        d.ellipse((x + i * r * 3 - r, y - r - up, x + i * r * 3 + r, y + r - up), fill="#9AA0A8")


def _chat(c, sc, img, wait, ava, x0, bottom, t, pop, alpha=1.0):
    """Аватар, «печатает…» до момента pop, потом сообщение; растёт из левого нижнего угла."""
    x = x0 + ava.width + sc.unit * 0.025
    put(c, ava, x0, bottom - ava.height, alpha, 0.6 + 0.4 * back(t, -0.1, 0.35))
    if t < pop:
        put(c, wait, x, bottom - wait.height)
        _dots(c, x + sc.unit * 0.055, bottom - wait.height / 2, sc.unit * 0.013, t)
        return x
    k = 0.7 + 0.3 * back(t, pop, 0.35)
    put(c, img, x - img.width * (1 - k) / 2, bottom - img.height + img.height * (1 - k) / 2, alpha, k)
    return x


def i_chat(sc: Scene):
    u = sc.unit
    img, ava, wait = _bubble(sc, u * 0.07), avatar(sc, int(u * 0.13)), box(u * 0.2, u * 0.11, u * 0.05, WHITE)

    def draw(t):
        c = blank(sc.W, sc.H)
        _chat(c, sc, img, wait, ava, u * 0.05, sc.H * 0.14 + max(img.height, ava.height), t, 0.45, 1 - leave(t, INTRO_SEC - 0.3, 0.28))
        return c
    return draw


def _panels(sc: Scene, color: str, tx: Text) -> tuple[Image.Image, Image.Image, Image.Image]:
    """Плакат с текстом целиком и две его половины, верхняя и нижняя."""
    whole, still, cut = blank(sc.W, sc.H, color), tx.still(), sc.H // 2
    put(whole, still, (sc.W - still.width) / 2, (sc.H - still.height) / 2)
    return whole, whole.crop((0, 0, sc.W, cut)), whole.crop((0, cut, sc.W, sc.H))


def i_curtain(sc: Scene):
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * 0.5, sc.unit * 0.19, on(sc.accent), align="center", lh=1.05)
    whole, top, bottom = _panels(sc, sc.accent, tx)

    def draw(t):
        p = leave(t, INTRO_SEC - 0.9, 0.85)
        if p == 0:
            return zoomed(whole, 1.06 - 0.06 * ease(t, 0, 0.8))
        c = blank(sc.W, sc.H)
        put(c, top, 0, -top.height * p)
        put(c, bottom, 0, top.height + bottom.height * p)
        return c
    return draw


def _letters_mask(sc: Scene) -> tuple[Image.Image, tuple[float, float]]:
    """Маска букв и точка внутри толстого штриха ближе к центру: через неё камера пролетает сквозь текст."""
    lines = full_lines(sc, sc.W * 0.9, sc.H * (0.44 if sc.low < 0.8 else 0.7), (WHITE, WHITE))
    layer = blank(sc.W, sc.H)
    _slam(layer, lines, sc, 9, sc.middle - sum(ln.h for _, ln in lines) / 2)
    mask = layer.getchannel("A")
    small = mask.resize((sc.W // 8, sc.H // 8), Image.BOX).filter(ImageFilter.GaussianBlur(2))
    px, (w, h) = small.load(), small.size
    x, y = max(((x, y) for x in range(w) for y in range(h)), key=lambda q: px[q] - 90 * math.hypot(q[0] / w - 0.5, q[1] / h - 0.5))
    return mask, ((x + 0.5) * 8, (y + 0.5) * 8)


def i_letters(sc: Scene):
    mask, (fx, fy) = _letters_mask(sc)

    def draw(t):
        fly = leave(t, INTRO_SEC - 1.0, 0.95)
        k = 1 + 0.04 * t / INTRO_SEC + 40 * fly
        x, y = fx * (1 - 1 / k), fy * (1 - 1 / k)
        hole = mask.resize((sc.W, sc.H), Image.BILINEAR, box=(x, y, x + sc.W / k, y + sc.H / k))
        c, a = Image.composite(blank(sc.W, sc.H, WHITE), blank(sc.W, sc.H, INK), hole), 1 - _x(t, INTRO_SEC - 0.25, 0.2)
        haze = 0.42 * (1 - min(fly * 8, 1))  # белая дымка в буквах: тёмный кадр на тёмном фоне не читается
        c.putalpha(hole.point(lambda v: int((255 - v + v * haze) * a)))
        return c
    return draw


def _torn(img: Image.Image, seed: str, depth: float) -> Image.Image:
    """Рваные края: картинка с неровной кромкой на чуть большем листе бумаги."""
    rnd, w, h, step = random.Random(seed), img.width, img.height, max(int(depth * 0.7), 4)

    def edge(x0, y0, x1, y1):
        j = lambda: rnd.uniform(0, depth)  # noqa: E731
        return ([(x, y0 + j()) for x in range(x0, x1, step)] + [(x1 - j(), y) for y in range(y0, y1, step)]
                + [(x, y1 - j()) for x in range(x1, x0, -step)] + [(x0 + j(), y) for y in range(y1, y0, -step)])
    paper, m = blank(w, h), int(depth * 1.2)
    ImageDraw.Draw(paper).polygon(edge(0, 0, w, h), fill="#F6F1E7")
    inner = Image.new("L", img.size, 0)
    ImageDraw.Draw(inner).polygon(edge(m, m, w - m, h - m), fill=255)
    paper.paste(img, (0, 0), ImageChops.multiply(inner, img.getchannel("A")))
    return paper


def i_paper(sc: Scene):
    tall = sc.low < 0.8
    pic = shadow(_torn(sc.pic(0, sc.W * 0.78, sc.H * (0.32 if tall else 0.4)), sc.text, sc.unit * 0.025), 20)
    tx = Text(sc.text, HAND, sc.W * 0.7, sc.H * (0.12 if tall else 0.2), sc.unit * 0.15, INK, align="center", lh=0.95)
    still = tx.still()
    strip = blank(still.width + tx.size * 0.4, still.height, "#F6F1E7")
    put(strip, still, tx.size * 0.2, 0)
    strip = shadow(_torn(strip, sc.text + "2", sc.unit * 0.012), 14)

    def draw(t):
        c, out = blank(sc.W, sc.H), leave(t, INTRO_SEC - 0.35, 0.33)
        s = int(t * 8)  # 8 поз в секунду: движение как в покадровой съёмке бумаги
        rnd, st = random.Random(s), s / 8 + 0.06
        a, b = back(st, -0.1, 0.45), back(st, 0.15, 0.45)
        put(c, pic, (sc.W - pic.width) / 2 - out * sc.W, sc.H * 0.08 - (1 - a) * sc.H * 0.5, angle=3 + rnd.uniform(-0.7, 0.7))
        put(c, strip, (sc.W - strip.width) / 2 + (1 - b + out) * sc.W, sc.H * (0.34 if tall else 0.43), angle=-3 + rnd.uniform(-0.7, 0.7))
        return c
    return draw


# ---------- финальные слайды ----------

def _soft(img: Image.Image, dark: float = 0.5) -> Image.Image:
    out = img.filter(ImageFilter.GaussianBlur(img.width / 40))
    out.alpha_composite(tint(*img.size, dark))
    return out


def o_freeze(sc: Scene):
    sharp, soft = sc.last, _soft(sc.last)
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * 0.5, sc.unit * 0.17, WHITE, sc.accent, "center")

    def draw(t):
        c = zoomed(Image.blend(sharp, soft, ease(t, 0, 0.6)), 1 + 0.06 * ease(t, 0, OUTRO_SEC))
        tx.rise(c, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t, 0.25)
        return c
    return draw


def o_photo(sc: Scene):
    base = _photo_text(sc)

    def draw(t):
        c = base(t, OUTRO_SEC)
        ImageDraw.Draw(c).rectangle((sc.W * 0.08, sc.H * (sc.low + 0.01), sc.W * (0.08 + 0.3 * ease(t, 0.5, 0.6)), sc.H * (sc.low + 0.01) + 7), fill=sc.accent)
        return c
    return draw


def o_split(sc: Scene):
    tall = sc.low < 0.8
    h, last = int(sc.H * (0.4 if tall else 0.52)), sc.last
    pic, panel = sc.pic(0, sc.W, h), blank(sc.W, sc.H - h, sc.bg)
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * (0.21 if tall else 0.32), sc.unit * 0.13, on(sc.bg), seen(sc))

    def draw(t):
        c, p = last.copy(), ease(t, 0, 0.5)
        put(c, zoomed(pic, 1 + 0.07 * t / OUTRO_SEC), 0, -h * (1 - p))
        put(c, panel, 0, sc.H - panel.height * p)
        tx.rise(c, sc.W * 0.08, h + sc.H * 0.03 if tall else h + (panel.height - tx.h) / 2, t, 0.35)
        return c
    return draw


def o_shrink(sc: Scene):
    last, tall = sc.last, sc.low < 0.8
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * (0.12 if tall else 0.24), sc.unit * 0.12, on(sc.bg), seen(sc), "center")

    def draw(t):
        c, p = blank(sc.W, sc.H, sc.bg), ease(t, 0, 0.7)
        k = 1 - (0.64 if tall else 0.5) * p
        img = _rounded(last.resize((int(sc.W * k), int(sc.H * k)), Image.BILINEAR), int(sc.unit * 0.05 * p))
        put(c, img, (sc.W - img.width) / 2, sc.H * (0.18 if sc.logo else 0.13) * p)
        tx.rise(c, (sc.W - tx.w) / 2, sc.H * ((0.56 if sc.logo else 0.52) if tall else 0.71), t, 0.4)
        return c
    return draw


def _cursor(size: int) -> Image.Image:
    img = blank(size, size * 1.4)
    pts = [(0, 0), (0, 1.0), (0.24, 0.78), (0.42, 1.2), (0.58, 1.13), (0.41, 0.72), (0.74, 0.72)]
    ImageDraw.Draw(img).polygon([(x * size + 2, y * size + 2) for x, y in pts], fill=INK, outline=WHITE, width=3)
    return img


def o_follow(sc: Scene):
    u, soft, ava = sc.unit, _soft(sc.last, 0.62), avatar(sc, int(sc.unit * 0.3))
    ring = box(ava.width + 16, ava.width + 16, ava.width / 2 + 8, WHITE)
    ring.alpha_composite(ava, (8, 8))
    tx = Text(sc.text, SEMI, sc.W * 0.82, sc.H * 0.2, u * 0.085, WHITE, align="center", lh=1.18)
    bw, bh, press, btn = int(u * 0.56), int(u * 0.125), 1.35, []
    for name, bg in zip(("Жазылу", "Дайын") if sc.kk else ("Подписаться", "Готово"), (sc.accent, "#3A3D43")):
        img, label = box(bw, bh, bh / 2, bg), Text(name, SEMI, bw * 0.8, bh * 0.75, u * 0.058, on(bg)).still()
        put(img, label, (bw - label.width) / 2 - (bh * 0.25 if btn else 0), (bh - label.height) / 2)
        if btn:  # галочка
            x, y, s = (bw + label.width) / 2 - bh * 0.25, bh * 0.3, bh * 0.4
            ImageDraw.Draw(img).line([(x, y + s * 0.5), (x + s * 0.35, y + s * 0.85), (x + s * 0.95, y + s * 0.15)], WHITE, 6, "curve")
        btn.append(img)
    cur = _cursor(int(u * 0.075))
    y0 = sc.middle - (ring.height + tx.h + bh + u * 0.14) / 2

    def draw(t):
        c, y = soft.copy(), y0 + ring.height + tx.h + u * 0.14
        put(c, ring, (sc.W - ring.width) / 2, y0, 1, 0.5 + 0.5 * back(t, 0, 0.45))
        tx.rise(c, (sc.W - tx.w) / 2, y0 + ring.height + u * 0.06, t, 0.15, 0.04)
        dip, p = 0.07 * max(0, 1 - abs(t - press) / 0.12), ease(t, 0.7, 0.55)
        put(c, btn[t >= press], (sc.W - bw) / 2, y, _x(t, 0.2, 0.15), 0.6 + 0.4 * back(t, 0.25, 0.4) - dip)
        put(c, cur, sc.W * (0.95 - 0.33 * p), y + bh * 0.5 + sc.H * 0.2 * (1 - p), min(p * 3, 1) * (1 - _x(t, 2.0, 0.3)), 1 - dip * 2)
        return c
    return draw


def o_comment(sc: Scene):
    u, last = sc.unit, sc.last
    soft, ava, r = _soft(last, 0.35), avatar(sc, int(u * 0.12)), int(u * 0.115)
    tx = Text(sc.text, SEMI, sc.W * 0.94 - ava.width - r - u * 0.17, sc.H * 0.3, u * 0.062, INK, lh=1.25)
    ph, fh = int(tx.h + u * 0.34), int(tx.h + u * 0.07)
    big = Text(sc.text, BLACK, sc.W * 0.86, sc.H * 0.38, u * 0.17, WHITE, sc.accent, "center")
    panel, fx, fy = _rounded(blank(sc.W, ph + 60, WHITE), int(u * 0.06)), int(u * 0.055 + ava.width), int(u * 0.15)
    d = ImageDraw.Draw(panel)
    d.rounded_rectangle((sc.W / 2 - u * 0.05, u * 0.025, sc.W / 2 + u * 0.05, u * 0.034), 4, fill="#D0D3D8")
    d.text((sc.W / 2, u * 0.085), "Пікірлер" if sc.kk else "Комментарии", font=ui_font(u * 0.048), fill=INK, anchor="mm")
    d.rounded_rectangle((fx, fy, sc.W - u * 0.055 - r, fy + fh), min(fh / 2, u * 0.07), fill="#F0F1F3")
    put(panel, ava, u * 0.03, fy + fh - ava.height)
    go = []
    for color in ("#C9CDD3", "#2F6BFF"):  # кнопка «отправить»: пустая и готовая
        go.append(box(r, r, r / 2, color))
        ImageDraw.Draw(go[-1]).line([(r * 0.5, r * 0.72), (r * 0.5, r * 0.3)], WHITE, 6)
        ImageDraw.Draw(go[-1]).line([(r * 0.3, r * 0.48), (r * 0.5, r * 0.28), (r * 0.7, r * 0.48)], WHITE, 6, "curve")

    def draw(t):
        c, sheet = Image.blend(last, soft, ease(t, 0, 0.4)), panel.copy()
        type_rows(ImageDraw.Draw(sheet), tx, fx + u * 0.045, fy + u * 0.035, _x(t, 0.35, 1.1))
        put(sheet, go[t > 1.45], sc.W - u * 0.03 - r, fy + fh - r, 1, 1 - 0.12 * max(0, 1 - abs(t - 1.6) / 0.12))
        put(c, sheet, 0, sc.H - ph * ease(t, 0.05, 0.45) + (ph + 60) * leave(t, 1.65, 0.35))
        big.rise(c, (sc.W - big.w) / 2, (sc.H - big.h) / 2, t, 1.75, 0.03)  # отправлено — тот же текст крупно
        return c
    return draw


def o_chat(sc: Scene):
    u, soft = sc.unit, _soft(sc.last, 0.45)
    img, ava, wait, s = _bubble(sc, u * 0.085), avatar(sc, int(u * 0.14)), box(u * 0.2, u * 0.11, u * 0.05, WHITE), int(u * 0.12)
    heart = blank(s, s)
    d = ImageDraw.Draw(heart)
    d.ellipse((s * 0.08, s * 0.12, s * 0.54, s * 0.58), fill="#FF3B5C")
    d.ellipse((s * 0.46, s * 0.12, s * 0.92, s * 0.58), fill="#FF3B5C")
    d.polygon([(s * 0.12, s * 0.46), (s * 0.88, s * 0.46), (s * 0.5, s * 0.92)], fill="#FF3B5C")

    def draw(t):
        c, bottom = soft.copy(), (sc.H + img.height) / 2
        x = _chat(c, sc, img, wait, ava, u * 0.06, bottom, t, 0.7)
        if t > 1.5:
            put(c, heart, x + img.width - s * 0.75, bottom - s * 0.4, 1, back(t, 1.5, 0.35))
        return c
    return draw


def o_grid(sc: Scene):
    cols, rows, gap = (2, 3, 8) if sc.H > sc.W else (3, 2, 8)
    cw, ch = (sc.W - gap * (cols + 1)) // cols, (sc.H - gap * (rows + 1)) // rows
    cells = [_rounded(_cover(sc.frames[i % len(sc.frames)].convert("RGBA"), cw, ch), 20) for i in range(cols * rows)]
    dim, last, ink = tint(sc.W, sc.H, 0.58), sc.last, blank(sc.W, sc.H, INK)
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * 0.5, sc.unit * 0.17, WHITE, sc.accent, "center")

    def draw(t):
        c = Image.blend(last, ink, ease(t, 0, 0.3))
        for i, cell in enumerate(cells):
            p = ease(t, i * 0.07, 0.45)
            put(c, cell, gap + (i % cols) * (cw + gap), gap + (i // cols) * (ch + gap) + (1 - p) * sc.H * 0.25, p, 0.8 + 0.2 * p)
        put(c, dim, 0, 0, ease(t, 0.55, 0.4))
        tx.rise(c, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t, 0.7)
        return c
    return draw


def o_big_type(sc: Scene):
    lines = full_lines(sc, sc.W * 0.88, sc.H * (0.44 if sc.low < 0.8 else 0.66), (on(sc.bg), seen(sc)))
    y0 = sc.middle - sum(ln.h for _, ln in lines) / 2

    def draw(t):
        c = blank(sc.W, sc.H, sc.bg)
        _slam(c, lines, sc, t, y0)
        return c
    return draw


def o_marquee(sc: Scene):
    n, piece = 7, sc.text.upper() + "  ·  "
    rh = sc.H / n
    font = ImageFont.truetype(str(FONTS_DIR / COND), int(rh * 0.8))
    pw = font.getlength(piece)
    row = blank(pw * (math.ceil(sc.W / pw) + 2), rh)
    for i in range(math.ceil(row.width / pw)):
        ImageDraw.Draw(row).text((i * pw, rh * 0.8), piece, font=font, fill=on(sc.bg), anchor="ls")
    row.putalpha(row.getchannel("A").point(lambda v: int(v * 0.16)))
    color = seen(sc)
    tx = Text(sc.text, BLACK, sc.W * 0.8, sc.H * 0.34, sc.unit * 0.13, on(color), align="center")
    band = blank(sc.W, tx.h + sc.unit * 0.14, color)

    def draw(t):
        c, p = blank(sc.W, sc.H, sc.bg), ease(t, 0.1, 0.45)
        for i in range(n):
            shift = (t * sc.W * 0.22 + i * pw * 0.37) % pw
            put(c, row, -shift if i % 2 else shift - pw, i * rh)
        if p:
            put(c, band.crop((0, 0, max(int(sc.W * p), 1), band.height)), 0, (sc.H - band.height) / 2)
        tx.rise(c, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t, 0.3)
        return c
    return draw


def o_circle(sc: Scene):
    last, far, color = sc.last, math.hypot(sc.W / 2, sc.H) + 6, blank(sc.W, sc.H, sc.bg)
    tx = Text(sc.text, WIDE, sc.W * 0.8, sc.H * 0.5, sc.unit * 0.15, on(sc.bg), seen(sc), "center")

    def draw(t):
        r, mask = far * ease(t, 0, 0.75), Image.new("L", (sc.W, sc.H), 0)
        ImageDraw.Draw(mask).ellipse((sc.W / 2 - r, sc.H - r, sc.W / 2 + r, sc.H + r), fill=255)
        c = Image.composite(color, last, mask)
        tx.rise(c, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t, 0.35, 0.06)
        return c
    return draw


def o_curtain(sc: Scene):
    last = sc.last
    tx = Text(sc.text, BLACK, sc.W * 0.84, sc.H * 0.5, sc.unit * 0.18, on(sc.bg), seen(sc), "center", 1.05)
    _, top, bottom = _panels(sc, sc.bg, tx)

    def draw(t):
        c, p = last.copy(), ease(t, 0, 0.55)
        put(c, top, 0, -top.height * (1 - p))
        put(c, bottom, 0, top.height + bottom.height * (1 - p))
        return c
    return draw


def o_letters(sc: Scene):
    mask, _ = _letters_mask(sc)
    inside = [_cover(f.convert("RGBA"), sc.W, sc.H) for f in (sc.photos or sc.frames)[:6]]
    if light(sc.bg) is False:  # тёмный кадр в буквах на тёмном фоне не читается
        for img in inside:
            img.alpha_composite(Image.new("RGBA", img.size, (255, 255, 255, 90)))
    color, last = blank(sc.W, sc.H, sc.bg), sc.last

    def draw(t):
        img = zoomed(inside[int(t / 0.5) % len(inside)], 1.1 + 0.08 * t / OUTRO_SEC)  # кадры внутри букв сменяются
        slide = Image.composite(img, color, zoomed(mask, 1.12 - 0.12 * ease(t, 0, 1.0)))
        return Image.blend(last, slide, ease(t, 0, 0.35))
    return draw


def o_marker(sc: Scene):
    color = seen(sc)
    tx = Text(sc.text, BLACK, sc.W * 0.8, sc.H * 0.5, sc.unit * 0.15, on(color), align="center", lh=1.24)
    strokes = _marker(tx, color, sc.text)

    def draw(t):
        c = blank(sc.W, sc.H, sc.bg)
        _marked(c, tx, strokes, (sc.W - tx.w) / 2, (sc.H - tx.h) / 2, t)
        return c
    return draw


def o_card(sc: Scene):
    u, soft, ava, m, pad = sc.unit, _soft(sc.last, 0.4), avatar(sc, int(sc.unit * 0.2)), int(sc.unit * 0.07), 60
    w = int(min(sc.W * 0.84, u * 0.95))
    tx = Text(sc.text, SEMI, w - 2 * m, sc.H * 0.3, u * 0.085, INK, lh=1.18)
    h, line = int(ava.height + tx.h + u * 0.25), sc.accent if not light(sc.accent) or seen(sc) == sc.accent != WHITE else INK
    card = box(w, h, u * 0.045, WHITE)
    card.alpha_composite(ava, (m, m))
    card = shadow(card, pad // 2)

    def draw(t):
        c, p, img = soft.copy(), back(t, 0, 0.55), card.copy()
        tx.rise(img, pad + m, pad + ava.height + u * 0.12, t, 0.3, 0.04)
        x, y = pad + m, pad + h - u * 0.075
        ImageDraw.Draw(img).rectangle((x, y, x + (w - 2 * m) * ease(t, 0.6, 0.7), y + u * 0.013), fill=line)
        put(c, img, (sc.W - img.width) / 2, (sc.H - img.height) / 2 + (1 - p) * sc.H * 0.5, angle=(1 - p) * -12)
        return c
    return draw


# ---------- сборка ----------

def _encode(draw, sec: float, W: int, H: int, dst: Path, codec: list[str]) -> Path:
    if dst.exists():
        return dst
    part, err = dst.with_suffix(f".part{dst.suffix}"), dst.with_suffix(".log")  # недописанный файл не сойдёт за готовый
    with open(err, "wb") as log_file:
        ff = subprocess.Popen([FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                               *codec, "-threads", CPU_THREADS, str(part)], stdin=subprocess.PIPE, stderr=log_file)
        try:
            for n in range(round(sec * FPS)):
                ff.stdin.write(draw(n / FPS).tobytes())
            ff.stdin.close()
            code = ff.wait(timeout=300)
        except BrokenPipeError:
            code = ff.wait(timeout=60)
        finally:
            if ff.poll() is None:
                ff.kill()
                ff.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg ошибка:\n{err.read_text(errors='replace')[-800:]}")
    err.unlink()
    part.rename(dst)
    return dst


def intro(key: str, sc: Scene, dst: Path) -> Path:
    """Заголовок → видео с прозрачностью."""
    return _encode(globals()[f"i_{key}"](sc), INTRO_SEC, sc.W, sc.H, dst, ["-c:v", "ffv1", "-pix_fmt", "yuva420p"])


def outro(key: str, sc: Scene, dst: Path) -> Path:
    """Финальный слайд → видео без звука."""
    draw, logo = globals()[f"o_{key}"](sc), None
    if sc.logo and key not in ("follow", "comment", "chat", "card"):  # в этих логотип уже стоит на месте аватара
        logo = sc.logo.convert("RGBA")
        logo.thumbnail((int(sc.W * 0.36), int(sc.H * 0.1)))

    def frame(t):
        c = draw(t)
        if logo:
            put(c, logo, (sc.W - logo.width) / 2, sc.H * 0.06, ease(t, 0.2, 0.4))
        return c
    return _encode(frame, OUTRO_SEC, sc.W, sc.H, dst, ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"])


def color(value: str, default: str) -> str:
    try:
        return styles.to_hex(value)[:7]
    except ValueError:
        return default
