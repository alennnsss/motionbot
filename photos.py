"""Поиск фото в интернете (бесплатные и легальные источники) и подготовка картинок.

Источники по порядку:
1. Pexels — если в .env есть PEXELS_API_KEY (бесплатный ключ, фото лучше всего подходят для роликов)
2. Openverse — без ключа, картинки под лицензиями Creative Commons
3. Wikimedia Commons — без ключа
"""

import json
import logging
import re
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from config import FFMPEG, FONTS_DIR, PEXELS_API_KEY
from styles import FONTS

log = logging.getLogger("motionbot.photos")
HEADERS = {"User-Agent": "MotionBot/1.0 (telegram video editor bot)"}


def _get_json(url: str, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, headers={**HEADERS, **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def _pexels(query: str, n: int) -> list[str]:
    q = urllib.parse.urlencode({"query": query, "per_page": n, "orientation": "portrait"})
    data = _get_json(f"https://api.pexels.com/v1/search?{q}", {"Authorization": PEXELS_API_KEY})
    return [p["src"]["large2x"] for p in data.get("photos", [])]


def _openverse(query: str, n: int) -> list[str]:
    # flickr отдаёт ботам 403 — не тратим на него попытки
    q = urllib.parse.urlencode({"q": query, "page_size": max(n * 3, 12), "mature": "false",
                                "license_type": "commercial", "excluded_source": "flickr"})
    data = _get_json(f"https://api.openverse.org/v1/images/?{q}")
    stems = {w[:5] for w in re.findall(r"[a-zа-яё0-9]+", query.lower()) if len(w) > 2}
    ranked = []
    for r in data.get("results", []):
        url = r.get("url", "")
        if "staticflickr" in url or not url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png")):
            continue
        text = " ".join([r.get("title") or ""] + [t.get("name", "") for t in r.get("tags") or []]).lower()
        hits = sum(1 for st in stems if st in text)
        if hits:  # в названии и тегах нет ни одного слова запроса — почти наверняка не то (ночные бабочки на «навес»)
            ranked.append((-hits, len(ranked), url))
    return [url for _, _, url in sorted(ranked)][:n]


def _wikimedia(query: str, n: int) -> list[str]:
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrnamespace": 6,
        "gsrsearch": f"{query} filetype:bitmap", "gsrlimit": n * 2,
        "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 1280,
    })
    data = _get_json(f"https://commons.wikimedia.org/w/api.php?{q}")
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    return [p["imageinfo"][0]["thumburl"] for p in pages if p.get("imageinfo")][:n]


def to_jpg(src: Path, dst: Path):
    """Любую картинку (webp, png...) приводим к jpg шириной до 1280."""
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale='min(1280,iw)':-2",
                    "-frames:v", "1", "-q:v", "3", str(dst)], check=True)


def search_photos(query: str, n: int, dest: Path, start_index: int = 0, check=None) -> list[Path]:
    """Ищет и скачивает до n фото по запросу. Возвращает пути к jpg.
    check(путь) → False отбрасывает фото (например, ИИ видит, что на нём не то); тогда берём следующее,
    а когда у источника кончились варианты или они не скачиваются — идём к следующему источнику."""
    dest.mkdir(parents=True, exist_ok=True)
    sources = ([_pexels] if PEXELS_API_KEY else []) + [_openverse, _wikimedia]
    want = n * 4 if check else n  # с проверкой берём запас кандидатов
    result, tried = [], 0
    for source in sources:
        try:
            urls = source(query, want)
        except Exception as e:
            log.warning("Поиск фото (%s) не сработал: %s", source.__name__, e)
            continue
        for url in urls:
            if len(result) >= n or tried >= 8:  # не больше 8 скачиваний и проверок на один запрос
                return result
            tried += 1
            raw = dest / f"raw_{start_index}_{tried}"
            out = dest / f"web_{start_index}_{len(result)}.jpg"
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=30) as r:
                    raw.write_bytes(r.read())
                to_jpg(raw, out)
            except Exception as e:
                log.warning("Не скачалось фото %s: %s", url, e)
                if getattr(e, "code", None) == 429:  # сайт просит подождать — остальные его ссылки тоже не скачаются
                    break
                continue
            finally:
                raw.unlink(missing_ok=True)
            if check and check(out) is False:
                log.info("Фото %s не подходит к «%s», ищу дальше", url, query)
                out.unlink(missing_ok=True)
                continue
            log.info("Фото по запросу «%s» взял из %s", query, source.__name__)
            result.append(out)
        if len(result) >= n:
            break
    return result


# ---------- Картинки к словам (C++, Python, Алматы...) ----------

def _wikipedia_image(query: str, lang: str) -> str | None:
    """Главная картинка статьи Википедии: логотип языка, фото города, портрет человека."""
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query, "gsrlimit": 3,
        "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 900,
    })
    data = _get_json(f"https://{lang}.wikipedia.org/w/api.php?{q}")
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    for p in pages:
        if p.get("thumbnail", {}).get("source"):
            return p["thumbnail"]["source"]
    return None


def term_image(query: str, cache_dir: Path) -> Path | None:
    """Ищет картинку для слова. Результат хранится в cache_dir, второй раз в интернет не ходим."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w+#-]+", "_", query.lower()).strip("_")[:60] or "x"
    out, miss = cache_dir / f"{slug}.png", cache_dir / f"{slug}.none"
    if out.exists():
        return out
    if miss.exists() and time.time() - miss.stat().st_mtime < 86400:
        return None
    url = None
    langs = ["ru", "en"] if re.search(r"[а-яёәғқңөұүһі]", query, re.IGNORECASE) else ["en", "ru"]
    for lang in langs:
        try:
            url = _wikipedia_image(query, lang)
        except Exception as e:
            log.warning("Википедия (%s) не ответила: %s", lang, e)
        if url:
            break
    if url:
        raw = cache_dir / f"{slug}.raw"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as r:
                raw.write_bytes(r.read())
            Image.open(raw).convert("RGBA").save(out)  # png: у логотипов сохраняется прозрачность
            return out
        except Exception as e:
            log.warning("Не скачалась картинка %s: %s", url, e)
        finally:
            raw.unlink(missing_ok=True)
    found = search_photos(query, 1, cache_dir / "tmp", 0)  # запасной вариант: фотостоки
    if found:
        Image.open(found[0]).convert("RGBA").save(out)
        found[0].unlink(missing_ok=True)
        return out
    miss.touch()
    return None


# ---------- Карточки для показа поверх видео ----------

ACCENT = (47, 107, 255)
CARD_BG = (18, 24, 44)


def _font(size: int):
    return ImageFont.truetype(str(FONTS_DIR / FONTS[0][2]), max(size, 10))


def _rounded(img: Image.Image, radius: int) -> Image.Image:
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, img.width - 1, img.height - 1), radius, fill=255)
    out = img.convert("RGBA")
    out.putalpha(Image.composite(out.getchannel("A"), mask, mask))
    return out


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    k = max(w / img.width, h / img.height)
    img = img.resize((max(int(img.width * k), w), max(int(img.height * k), h)), Image.LANCZOS)
    left, top = (img.width - w) // 2, (img.height - h) // 3  # чуть выше центра: обычно там лицо или предмет
    return img.crop((left, top, left + w, top + h))


def _contain(img: Image.Image, w: int, h: int) -> Image.Image:
    k = min(w / img.width, h / img.height)
    return img.resize((max(int(img.width * k), 1), max(int(img.height * k), 1)), Image.LANCZOS)


def _is_logo(img: Image.Image) -> bool:
    """Логотип: прозрачный фон или маленькая картинка. Его не растягиваем, а ставим на тёмную плашку."""
    if img.mode == "RGBA" and img.getchannel("A").getextrema()[0] < 250:
        return True
    return max(img.size) < 360


def _pill(draw: ImageDraw.ImageDraw, text: str, x: int, y: int, size: int, anchor: str = "rb"):
    """Синяя подпись-«таблетка», как в примерах монтажа."""
    font = _font(size)
    tw = draw.textlength(text, font=font)
    pad_x, pad_y = size * 0.6, size * 0.35
    w, h = tw + pad_x * 2, size + pad_y * 2
    left = {"rb": x - w, "lb": x, "mb": x - w / 2, "lt": x, "mt": x - w / 2}[anchor]
    top = y - h if anchor.endswith("b") else y
    draw.rounded_rectangle((left, top, left + w, top + h), h / 2, fill=ACCENT + (255,))
    draw.text((left + w / 2, top + h / 2), text, font=font, fill="white", anchor="mm")


def make_card(src: Path, dst: Path, W: int, H: int, style: str, label: str = "") -> None:
    """Готовит картинку для показа поверх видео (png с прозрачностью нужного размера).

    card — карточка со скруглёнными углами вверху кадра; top — на всю ширину в верхней половине;
    full — на весь экран.
    """
    img = Image.open(src)
    img = img.convert("RGBA")
    logo = _is_logo(img)
    label = label.strip()

    if style == "full":
        if logo:
            out = Image.new("RGBA", (W, H), CARD_BG + (255,))
            pic = _contain(img, int(W * 0.6), int(H * 0.35))
            out.alpha_composite(pic, ((W - pic.width) // 2, int(H * 0.3 - pic.height / 2)))
        else:
            out = _cover(img, W, H)
        if label:
            _pill(ImageDraw.Draw(out), label, int(W * 0.06), int(H * 0.06), int(H * 0.03), "lt")
        out.save(dst)
        return

    if style == "top":
        h = int(H * 0.46)
        if logo:
            out = Image.new("RGBA", (W, h), CARD_BG + (255,))
            pic = _contain(img, int(W * 0.5), int(h * 0.6))
            out.alpha_composite(pic, ((W - pic.width) // 2, (h - pic.height) // 2))
        else:
            out = _cover(img, W, h)
        d = ImageDraw.Draw(out)
        d.rectangle((0, h - max(H // 300, 3), W, h), fill=ACCENT + (255,))
        if label:
            _pill(d, label, W // 2, h - int(H * 0.02), int(H * 0.027), "mb")
        out.save(dst)
        return

    # card
    cw = int(W * 0.86) // 2 * 2
    if logo:
        ch = int(cw * 0.34)
        out = Image.new("RGBA", (cw, ch), CARD_BG + (240,))
        pic = _contain(img, int(ch * 0.62), int(ch * 0.62))
        d = ImageDraw.Draw(out)
        if label:  # логотип слева, крупная подпись справа (как «C++ курс» в примере)
            out.alpha_composite(pic, (int(ch * 0.2), (ch - pic.height) // 2))
            d.text((int(ch * 0.2) + pic.width + int(ch * 0.16), ch // 2), label, font=_font(int(ch * 0.3)),
                   fill="white", anchor="lm")
        else:
            out.alpha_composite(pic, ((cw - pic.width) // 2, (ch - pic.height) // 2))
    else:
        aspect = min(max(img.width / img.height, 1.15), 1.7)
        ch = min(int(cw / aspect), int(H * 0.34))
        out = _cover(img, cw, ch)
        if label:
            _pill(ImageDraw.Draw(out), label, cw - int(ch * 0.05), ch - int(ch * 0.05), int(H * 0.025))
    _rounded(out, int(cw * 0.045)).save(dst)
