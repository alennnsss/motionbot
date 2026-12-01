"""Поиск фото в интернете (бесплатные и легальные источники) и подготовка картинок.

Источники по порядку:
1. Pexels — если в .env есть PEXELS_API_KEY (бесплатный ключ, фото лучше всего подходят для роликов)
2. Openverse — без ключа, картинки под лицензиями Creative Commons
3. Wikimedia Commons — без ключа
"""

import json
import logging
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from config import FFMPEG, PEXELS_API_KEY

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
    q = urllib.parse.urlencode({"q": query, "page_size": n * 3, "mature": "false", "license_type": "commercial"})
    data = _get_json(f"https://api.openverse.org/v1/images/?{q}")
    urls = [r["url"] for r in data.get("results", []) if r.get("url", "").lower().split("?")[0].endswith((".jpg", ".jpeg", ".png"))]
    return urls[:n]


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


def search_photos(query: str, n: int, dest: Path, start_index: int = 0) -> list[Path]:
    """Ищет и скачивает до n фото по запросу. Возвращает пути к jpg."""
    dest.mkdir(parents=True, exist_ok=True)
    sources = ([_pexels] if PEXELS_API_KEY else []) + [_openverse, _wikimedia]
    urls = []
    for source in sources:
        try:
            urls = source(query, n)
        except Exception as e:
            log.warning("Поиск фото (%s) не сработал: %s", source.__name__, e)
            continue
        if urls:
            log.info("Фото по запросу «%s» нашлись через %s", query, source.__name__)
            break

    result = []
    for i, url in enumerate(urls):
        raw = dest / f"raw_{start_index}_{i}"
        out = dest / f"web_{start_index}_{i}.jpg"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as r:
                raw.write_bytes(r.read())
            to_jpg(raw, out)
            result.append(out)
        except Exception as e:
            log.warning("Не скачалось фото %s: %s", url, e)
        finally:
            raw.unlink(missing_ok=True)
    return result
