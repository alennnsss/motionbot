"""Поиск фото и видео в интернете (бесплатные и легальные источники) и подготовка картинок.

Pinterest сюда не добавляем: его правила запрещают хранить пины и делать из них новый контент.
Перебивки сначала ищем среди видео Pexels и Pixabay (search_media), фото — запасной вариант.

Источники по порядку:
1. Pexels — если в .env есть PEXELS_API_KEY (бесплатный ключ, фото лучше всего подходят для роликов)
2. Pixabay — если есть PIXABAY_API_KEY (тоже бесплатный, получить проще)
3. StockSnap — без ключа, настоящий фотосток (CC0), но небольшой
4. Openverse — без ключа, картинки под лицензиями Creative Commons
5. Wikimedia Commons — без ключа
"""

import io
import json
import logging
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw

from config import FFMPEG, PEXELS_API_KEY, PIXABAY_API_KEY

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


def _pixabay(query: str, n: int) -> list[str]:
    q = urllib.parse.urlencode({"key": PIXABAY_API_KEY, "q": query, "per_page": max(n, 3), "image_type": "photo",  # меньше 3 — ошибка 400
                                "orientation": "vertical", "safesearch": "true"})
    return [h["largeImageURL"] for h in _get_json(f"https://pixabay.com/api/?{q}").get("hits", [])]


def _stocksnap(query: str, n: int) -> list[str]:
    q = urllib.parse.urlencode({"q": query, "page_size": n, "source": "stocksnap"})
    return [r["url"] for r in _get_json(f"https://api.openverse.org/v1/images/?{q}").get("results", []) if r.get("url")]


MIN_WIDTH = 800  # меньше — на весь экран видны пиксели


def _openverse(query: str, n: int) -> list[str]:
    # без ключа Openverse отдаёт не больше 20 за раз (иначе 401); flickr отдаёт ботам 403 — не тратим на него попытки
    q = urllib.parse.urlencode({"q": query, "page_size": min(max(n * 3, 12), 20), "mature": "false",
                                "license_type": "commercial", "excluded_source": "flickr"})
    data = _get_json(f"https://api.openverse.org/v1/images/?{q}")
    stems = {w[:5] for w in re.findall(r"[a-zа-яё0-9]+", query.lower()) if len(w) > 2}
    ranked = []
    for r in data.get("results", []):
        url = r.get("url", "")
        if "staticflickr" in url or not url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png")):
            continue
        if (r.get("width") or MIN_WIDTH) < MIN_WIDTH:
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
        "prop": "imageinfo", "iiprop": "url|size", "iiurlwidth": 1920,
    })
    data = _get_json(f"https://commons.wikimedia.org/w/api.php?{q}")
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    infos = [p["imageinfo"][0] for p in pages if p.get("imageinfo")]
    return [i["thumburl"] for i in infos if i.get("width", MIN_WIDTH) >= MIN_WIDTH][:n]


def to_jpg(src: Path, dst: Path):
    """Любую картинку (webp, png...) приводим к jpg шириной до 1920."""
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(src), "-vf", "scale='min(1920,iw)':-2",
                    "-frames:v", "1", "-q:v", "3", str(dst)], check=True)


def _download(url: str, out: Path) -> Path:
    raw = out.with_suffix(".raw")
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as r:
            raw.write_bytes(r.read())
        to_jpg(raw, out)
    finally:
        raw.unlink(missing_ok=True)
    return out


MAX_PICKS = 4  # сколько раз за один запрос спрашивать ИИ: каждый показ картинок стоит денег
CANDIDATES = 5  # столько фото из одного источника ИИ сравнивает между собой
POOL = 20  # из стольких верхних результатов берём кандидатов: у частого запроса («31 декабря») фото каждый раз разные
_shown: dict[str, None] = {}  # недавние кандидаты всех роликов, старые первыми
_shown_lock = threading.Lock()


def _fresh(urls: list[str], n: int) -> list[str]:
    """n ссылок вперемешку; те, что недавно уже брали, — только если новых не хватает."""
    with _shown_lock:
        new = [u for u in urls if u not in _shown]
        picked = (random.sample(new, len(new)) + [u for u in _shown if u in urls])[:n]
        for u in picked:
            _shown.pop(u, None)
            _shown[u] = None
        for u in list(_shown)[:-3000]:
            del _shown[u]
    return picked


def search_photos(query: str, n: int, dest: Path, start_index: int = 0, pick=None) -> list[Path]:
    """Ищет и скачивает до n фото по запросу. Возвращает пути к jpg.
    pick([пути]) → номера подходящих, лучшее первым (ИИ сравнивает кандидатов); None — сравнить нечем, берём по порядку.
    Ничего не подошло — следующий источник, потом запрос короче: длинный фотостоки часто не находят."""
    dest.mkdir(parents=True, exist_ok=True)
    sources = ([_pexels] if PEXELS_API_KEY else []) + ([_pixabay] if PIXABAY_API_KEY else []) + [_stocksnap, _openverse, _wikimedia]
    words, result, seen, picks = query.split(), [], set(), 0
    for q in [query] + ([" ".join(words[-2:])] if len(words) > 2 else []):
        for source in sources:
            want = CANDIDATES if pick else n - len(result)
            try:
                urls = _fresh([u for u in source(q, POOL) if u not in seen], want + 2)  # +2: часть ссылок не скачивается
            except Exception as e:
                log.warning("Поиск фото (%s) не сработал: %s", source.__name__, e)
                continue
            found = []
            for url in urls:
                if len(found) >= want:
                    break
                seen.add(url)
                try:
                    found.append(_download(url, dest / f"cand_{start_index}_{len(seen)}.jpg"))
                except Exception as e:
                    log.warning("Не скачалось фото %s: %s", url, e)
                    if getattr(e, "code", None) == 429:  # сайт просит подождать — остальные его ссылки тоже не скачаются
                        break
            order = pick(found) if pick and found else None
            picks += bool(pick and found)
            good = found if order is None else [found[i] for i in order]
            for path in good[:n - len(result)]:
                result.append(path.rename(dest / f"web_{start_index}_{len(result)}.jpg"))
                log.info("Фото по запросу «%s» взял из %s", q, source.__name__)
            for path in found:
                path.unlink(missing_ok=True)
            if len(result) >= n or picks >= MAX_PICKS:
                return result
    return result


# ---------- Видео-перебивки ----------

CLIP_SEC = 6  # длиннее перебивки не бывают, лишнее не храним


def _best_file(files: list[tuple[int, int, str]]) -> str | None:
    """Самый лёгкий файл, которого хватает на 1080p; нет такого — самый крупный от 720. files: [(ширина, высота, ссылка)]."""
    good = sorted((min(w, h), url) for w, h, url in files if url and w and h and min(w, h) >= 720)
    return next((url for side, url in good if side >= 1080), good[-1][1] if good else None)


def _pexels_videos(query: str, n: int) -> list[tuple[str, str]]:
    q = urllib.parse.urlencode({"query": query, "per_page": n, "orientation": "portrait"})
    data = _get_json(f"https://api.pexels.com/v1/videos/search?{q}", {"Authorization": PEXELS_API_KEY})
    found = [(v["image"], _best_file([(f.get("width"), f.get("height"), f.get("link")) for f in v.get("video_files", [])]))
             for v in data.get("videos", [])]
    return [x for x in found if x[1]]


def _pixabay_videos(query: str, n: int) -> list[tuple[str, str]]:
    # фильтра по ориентации у видео нет: просим больше и ставим вертикальные вперёд
    q = urllib.parse.urlencode({"key": PIXABAY_API_KEY, "q": query, "per_page": 50, "video_type": "film", "safesearch": "true"})
    found = []
    for hit in _get_json(f"https://pixabay.com/api/videos/?{q}").get("hits", []):
        files = [f for f in hit["videos"].values() if f.get("url")]
        url = _best_file([(f["width"], f["height"], f["url"]) for f in files])
        if url:
            found.append((files[0]["width"] > files[0]["height"], files[0]["thumbnail"], url))
    return [(thumb, url) for _, thumb, url in sorted(found, key=lambda x: x[0])][:n]


def _download_clip(url: str, out: Path) -> Path:
    raw, part = out.with_suffix(".raw"), out.with_suffix(".part.mp4")
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=60) as r, open(raw, "wb") as f:
            shutil.copyfileobj(r, f)
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-t", str(CLIP_SEC), "-i", str(raw), "-an", "-vf",
                        "scale='if(gt(iw,ih),-2,min(1080,iw))':'if(gt(iw,ih),min(1080,ih),-2)',fps=30,format=yuv420p",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", str(part)], check=True, timeout=300)
        part.rename(out)
    finally:
        raw.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    return out


def search_media(query: str, dest: Path, key: int, pick=None) -> Path | None:
    """Перебивка по запросу: сначала живое видео (Pexels, Pixabay), не нашлось — фото. pick сравнивает превью видео."""
    dest.mkdir(parents=True, exist_ok=True)
    for source in ([_pexels_videos] if PEXELS_API_KEY else []) + ([_pixabay_videos] if PIXABAY_API_KEY else []):
        thumbs = []
        try:
            links = dict(source(query, POOL))
            for i, thumb in enumerate(_fresh(list(links), CANDIDATES)):
                try:
                    thumbs.append((_download(thumb, dest / f"thumb_{key}_{i}.jpg"), links[thumb]))
                except Exception as e:
                    log.warning("Не скачалось превью %s: %s", thumb, e)
            order = pick([p for p, _ in thumbs]) if pick and thumbs else None
            for i in range(len(thumbs)) if order is None else order:
                try:
                    out = _download_clip(thumbs[i][1], dest / f"clip_{key}.mp4")
                    log.info("Видео по запросу «%s» взял из %s", query, source.__name__)
                    return out
                except Exception as e:
                    log.warning("Не скачалось видео %s: %s", thumbs[i][1], e)
        except Exception as e:
            log.warning("Поиск видео (%s) не сработал: %s", source.__name__, re.sub(r"key=[^&\s]+", "key=…", str(e)))
        finally:
            for path, _ in thumbs:
                path.unlink(missing_ok=True)
    return next(iter(search_photos(query, 1, dest, key, pick)), None)


# ---------- Картинки к словам (C++, Python, Алматы...) ----------

def _wikipedia_images(query: str, lang: str) -> list[str]:
    """Главные картинки статей Википедии: логотип языка, фото города, портрет человека."""
    q = urllib.parse.urlencode({
        "action": "query", "format": "json", "generator": "search", "gsrsearch": query, "gsrlimit": 3,
        "prop": "pageimages", "piprop": "thumbnail", "pithumbsize": 1600,
    })
    data = _get_json(f"https://{lang}.wikipedia.org/w/api.php?{q}")
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    return [p["thumbnail"]["source"] for p in pages if p.get("thumbnail", {}).get("source")]


def term_image(query: str, cache_dir: Path, pick=None) -> Path | None:
    """Ищет картинку для слова (pick — как в search_photos). Результат хранится в cache_dir, второй раз в интернет не ходим."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^\w+#-]+", "_", query.lower()).strip("_")[:60] or "x"
    out, miss = cache_dir / f"{slug}.png", cache_dir / f"{slug}.none"
    if out.exists():
        return out
    if miss.exists() and time.time() - miss.stat().st_mtime < 86400:
        return None
    langs = ["ru", "en"] if re.search(r"[а-яёәғқңөұүһі]", query, re.IGNORECASE) else ["en", "ru"]
    for lang in langs:
        try:
            urls = _wikipedia_images(query, lang)
        except Exception as e:
            log.warning("Википедия (%s) не ответила: %s", lang, e)
            continue
        found = []
        for i, url in enumerate(urls if pick else urls[:1]):
            png = cache_dir / f"{slug}.{i}.tmp.png"  # png: у логотипов сохраняется прозрачность
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=30) as r:
                    Image.open(io.BytesIO(r.read())).convert("RGBA").save(png)
                found.append(png)
            except Exception as e:
                log.warning("Не скачалась картинка %s: %s", url, e)
        order = pick(found) if pick and found else None
        good = found if order is None else [found[i] for i in order]
        if good:
            good[0].rename(out)
        for png in found:
            png.unlink(missing_ok=True)
        if good:
            return out
    found = search_photos(query, 1, cache_dir / "tmp" / slug, 0, pick)  # запасной вариант: фотостоки
    if found:
        Image.open(found[0]).convert("RGBA").save(out)
        found[0].unlink(missing_ok=True)
        return out
    miss.touch()
    return None


# ---------- Помощники для карточек (motion.py), титров и слайдов ----------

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
    """Логотип: прозрачный фон или маленькая картинка. Его не растягиваем, а ставим на ровный фон."""
    if img.mode == "RGBA" and img.getchannel("A").getextrema()[0] < 250:
        return True
    return max(img.size) < 360
