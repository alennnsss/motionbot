"""Живые вставки: фото медленно наезжает внутри своей рамки, логотип «впрыгивает», подпись выезжает по словам.
Рисуем короткий клип (PIL + ffmpeg, как заголовки в titles.py), в ролик его ставит editor."""

import hashlib
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

from photos import _contain, _cover, _is_logo, _rounded
from titles import (INK, SEMI, WHITE, TOP_SHARE, Text, _encode, back, blank, ease, put, shade, zoomed)

PAPER, DARK = "#F4F2EE", "#17181B"  # фон под логотипом: нейтральный, а не фирменный синий на каждой карточке
CARD_LOW = 0.43  # ниже этой доли кадра карточка не опускается


def _logo_bg(img: Image.Image) -> str:
    """Светлый логотип — на тёмном фоне, остальные на светлом: так их рисуют сами бренды."""
    small = img.resize((32, 32))
    seen = [(r + g + b) / 3 for r, g, b, a in small.getdata() if a > 128]
    return DARK if seen and sum(seen) / len(seen) > 200 else PAPER


def clip(src: Path, dst: Path, W: int, H: int, style: str, label: str, sec: float) -> Path:
    """Картинка → клип длиной sec. style: card — карточка со скруглением, top — верхняя половина, full — весь кадр,
    behind — фон за человеком (низ кадра закроет сам ролик)."""
    img = Image.open(src).convert("RGBA")
    logo, label = _is_logo(img), label.strip()
    cw = int(W * 0.86) // 2 * 2
    if style == "card":
        w, h = cw, int(cw * 0.36 if logo else min(cw / min(max(img.width / img.height, 1.15), 1.7), H * 0.34)) // 2 * 2
    else:
        w, h = W, int(H * TOP_SHARE) // 2 * 2 if style == "top" else H
    radius = int(cw * 0.045)
    draw = _logo(img, w, h, label, style, sec) if logo else _photo(img, w, h, label, style, sec, src)

    def frame(t):
        c = draw(t)
        return _rounded(c, radius) if style == "card" else c
    codec = ["-c:v", "ffv1", "-pix_fmt", "yuva420p"] if style == "card" else \
        ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p"]
    return _encode(frame, sec, w, h, dst, codec)


def _photo(img, w, h, label, style, sec, src):
    if style == "behind":
        body = _cover(img, w, int(h * 0.74)).filter(ImageFilter.GaussianBlur(w / 480))  # чуть мягче и темнее: человек отделяется
        pic = blank(w, h, "#000000")
        pic.paste(ImageEnhance.Brightness(body.convert("RGB")).enhance(0.88), (0, 0))
    else:
        pic = blank(w, h, "#000000")
        pic.alpha_composite(_cover(img, w, h))
    closer = int(hashlib.md5(str(src).encode()).hexdigest(), 16) % 2  # одни фото приближаются, другие отдаляются
    tx = dark = None
    if label:
        size = w * 0.085
        tx, dark = Text(label, SEMI, w * 0.84, h * 0.3, size, WHITE), shade(w, h, 0.6)
        y = h * 0.5 - tx.h if style in ("full", "behind") else h - tx.h - w * 0.05  # ниже — субтитры

    def draw(t):
        p = t / sec
        c = zoomed(pic, 1 + 0.09 * (p if closer else 1 - p))
        if tx:
            c.alpha_composite(dark)
            tx.rise(c, w * 0.06, y, t, 0.1)
        return c
    return draw


def _logo(img, w, h, label, style, sec):
    img = img.crop(img.getchannel("A").getbbox() or (0, 0, *img.size))
    color = _logo_bg(img)
    ink = WHITE if color == DARK else INK
    row = style == "card" and bool(label)  # на карточке подпись справа от логотипа, на большом поле — под ним
    pic = _contain(img, int(w * (0.3 if row else 0.5)), int(h * {"card": 0.6, "top": 0.42}.get(style, 0.2)))
    tx = Text(label, SEMI, w * 0.52 if row else w * 0.8, h * (0.6 if row else 0.2), w * 0.1, ink) if label else None
    gap = w * 0.05 if tx else 0
    if row:
        x = (w - pic.width - gap - tx.w) / 2
        at, tat = (x, (h - pic.height) / 2), (x + pic.width + gap, (h - tx.h) / 2)
    else:
        y = (h - pic.height - gap - (tx.h if tx else 0)) / (2.6 if h > w else 2)
        at, tat = ((w - pic.width) / 2, y), ((w - tx.w) / 2 if tx else 0, y + pic.height + gap)

    def draw(t):
        c = blank(w, h, color)
        put(c, pic, *at, min(t * 6, 1), (0.6 + 0.4 * back(t, 0, 0.45)) * (1 + 0.05 * ease(t, 0.45, max(sec - 0.45, 0.1))))
        if tx:
            tx.rise(c, *tat, t, 0.18)
        return c
    return draw
