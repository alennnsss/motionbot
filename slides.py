"""Слайды по примеру клиента и карточки с датами и названиями: рисуем картинку (PIL), в ролик её ставит editor.

ИИ смотрит на присланный пример и описывает такой же слайд словами: фон, тексты, фигуры, где что стоит
(ai.slide_design). Здесь описание проверяется (clean) и рисуется (render). Координаты — доли кадра от 0 до 1."""

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

import styles
from config import FONTS_DIR
from photos import _cover, _rounded

FONT_FILES = {title: file for title, _, file in styles.FONTS}


def _num(v, lo: float, hi: float, default: float) -> float:
    return min(max(float(v), lo), hi) if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def _color(v, default: str) -> str:
    try:
        return styles.to_hex(str(v))[:7]
    except ValueError:
        return default


def _box(el: dict) -> list[float]:
    x, y = _num(el.get("x"), 0, 0.95, 0.08), _num(el.get("y"), 0, 0.95, 0.3)
    return [x, y, min(_num(el.get("w"), 0.01, 1, 0.84), 1 - x), min(_num(el.get("h"), 0.005, 1, 0.2), 1 - y)]


def clean(data) -> dict | None:
    """Ответ ИИ → безопасное описание слайда. None — рисовать нечего (нет ни одного текста)."""
    if not isinstance(data, dict):
        return None
    bg = data.get("bg") if isinstance(data.get("bg"), dict) else {}
    colors = bg.get("colors") if isinstance(bg.get("colors"), list) and bg.get("colors") else ["#111111"]
    result = {"bg": bg.get("type") if bg.get("type") in ("solid", "gradient", "video") else "solid",
              "colors": [_color(c, "#111111") for c in colors[:2]], "elements": []}
    for el in (data.get("elements") if isinstance(data.get("elements"), list) else [])[:12]:
        if not isinstance(el, dict):
            continue
        item = {"type": el.get("type"), "box": _box(el), "radius": _num(el.get("radius"), 0, 0.5, 0)}
        if item["type"] == "text" and isinstance(el.get("text"), str) and el["text"].strip():
            item.update(text=el["text"].strip()[:150], color=_color(el.get("color"), "#FFFFFF"),
                        font=el.get("font") if el.get("font") in FONT_FILES else "Montserrat",
                        align=el.get("align") if el.get("align") in ("left", "center", "right") else "center")
        elif item["type"] == "rect":
            item["color"] = _color(el.get("color"), "#222222")
        elif item["type"] == "image" and isinstance(el.get("from"), list) and len(el["from"]) == 4:
            item["from"] = _box(dict(zip("xywh", el["from"])))
        else:
            continue
        result["elements"].append(item)
    return result if any(e["type"] == "text" for e in result["elements"]) else None


def _fit_text(d: ImageDraw.ImageDraw, text: str, file: str, w: int, h: int, largest: int = 10_000) -> tuple[str, ImageFont.FreeTypeFont]:
    """Самый крупный размер, при котором текст с переносами по словам влезает в рамку, но не крупнее largest."""
    size = max(min(h, largest), 12)
    while True:
        font = ImageFont.truetype(str(FONTS_DIR / file), size)
        lines = [""]
        for word in text.split():
            cand = f"{lines[-1]} {word}".strip()
            if lines[-1] and d.textlength(cand, font=font) > w:
                lines.append(word)
            else:
                lines[-1] = cand
        joined = "\n".join(lines)
        x0, y0, x1, y1 = d.multiline_textbbox((0, 0), joined, font=font, spacing=size * 0.12)
        if (x1 - x0 <= w and y1 - y0 <= h) or size <= 12:
            return joined, font
        size = max(int(size * 0.94), 12)


def _draw_text(img: Image.Image, text: str, file: str, box: tuple[int, int, int, int], color: str, align: str,
               fit: str = ""):
    """fit — текст, по которому выбрать размер (кадры счётчика рисуются одним размером, без прыжков)."""
    x, y, w, h = box
    d = ImageDraw.Draw(img)
    largest = _fit_text(d, fit, file, w, h)[1].size if fit else 10_000
    text, font = _fit_text(d, text, file, w, h, largest)
    ax = {"left": x, "center": x + w / 2, "right": x + w}[align]
    d.multiline_text((ax, y + h / 2), text, font=font, fill=color, align=align, spacing=font.size * 0.12,
                     anchor={"left": "lm", "center": "mm", "right": "rm"}[align])


def render(design: dict, dst: Path, W: int, H: int, ref: Path, frame: Path | None = None) -> Path:
    """Описание слайда → картинка W×H. frame — кадр ролика для фона "video"."""
    colors = design["colors"]
    if design["bg"] == "video" and frame:
        img = _cover(Image.open(frame).convert("RGBA"), W, H).filter(ImageFilter.GaussianBlur(W / 60))
        img = ImageEnhance.Brightness(img).enhance(0.5)
    else:
        img = Image.new("RGBA", (W, H), colors[0])
        if design["bg"] == "gradient" and len(colors) > 1:
            img.paste(Image.new("RGBA", (W, H), colors[1]), mask=Image.linear_gradient("L").resize((W, H)))
    for el in design["elements"]:
        x, y, w, h = (int(v * s) for v, s in zip(el["box"], (W, H, W, H)))
        w, h = max(w, 2), max(h, 2)
        radius = int(el["radius"] * min(w, h))
        if el["type"] == "text":
            _draw_text(img, el["text"], FONT_FILES[el["font"]], (x, y, w, h), el["color"], el["align"])
        elif el["type"] == "rect":
            ImageDraw.Draw(img).rounded_rectangle((x, y, x + w, y + h), radius, fill=el["color"])
        else:  # кусок самого примера: логотип, товар, фото
            with Image.open(ref) as src:
                fx, fy, fw, fh = (v * s for v, s in zip(el["from"], (src.width, src.height) * 2))
                part = src.convert("RGBA").crop((int(fx), int(fy), int(fx + max(fw, 2)), int(fy + max(fh, 2))))
            img.alpha_composite(_rounded(_cover(part, w, h), radius), (x, y))
    img.convert("RGB").save(dst)
    return dst


MONTHS = re.compile(r"январ|феврал|март|апрел|\bма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр|қаңтар|ақпан|"
                    r"наурыз|сәуір|мамыр|маусым|шілде|тамыз|қыркүйек|қазан|қараша|желтоқсан", re.IGNORECASE)


def count_frames(text: str, n: int = 12) -> list[str]:
    """Тексты кадров счётчика: число набегает до итогового («85 млн» → 10, 31, …, 85). Пусто — считать нечего:
    даты и годы не считаем (1947 набегающим выглядит странно), дробные тоже."""
    m = re.search(r"\d(?:[\d \u00a0\u202f]*\d)?", text)
    if not m or MONTHS.search(text) or re.match(r"[.,]\d", text[m.end():]):
        return []
    digits = re.sub(r"\D", "", m.group())
    v = int(digits)
    sep = next((c for c in m.group() if not c.isdigit()), "")
    if v < 10 or (len(digits) == 4 and 1800 <= v <= 2100 and not sep):
        return []
    lo = 10 ** (len(digits) - 1)  # столько же цифр, сколько в итоге: карточка не меняет ширину
    vals = [round(lo + (v - lo) * (1 - (1 - k / n) ** 3)) for k in range(1, n + 1)]  # быстро в начале, плавно к концу
    return [text[:m.start()] + f"{x:,}".replace(",", sep) + text[m.end():] for x in vals]


def fact_card(dst: Path, W: int, H: int, text: str, note: str, font: str, fit: str = "") -> Path:
    """Дата, цена или название крупно на белой карточке, под ним мелкое пояснение.
    fit — итоговый текст для кадров счётчика: размер карточки и шрифта берём по нему."""
    file = FONT_FILES.get(font, FONT_FILES["Montserrat"])
    cw, pad = int(W * 0.72) // 2 * 2, int(W * 0.05)
    th, nh = int(H * (0.06 if len(fit or text) <= 11 else 0.1)), int(H * 0.024) if note else 0
    out = Image.new("RGBA", (cw, (th + nh + 2 * pad + (pad // 3 if note else 0)) // 2 * 2), "#FFFFFF")
    _draw_text(out, text, file, (pad, pad, cw - 2 * pad, th), "#111111", "center", fit)
    if note:
        _draw_text(out, note, FONT_FILES["Montserrat Medium"], (pad, pad + th + pad // 3, cw - 2 * pad, nh), "#5A5F6B", "center")
    _rounded(out, int(cw * 0.06)).save(dst)
    return dst
