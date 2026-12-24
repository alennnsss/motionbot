"""Ссылка на сайт → текст, картинки и факты для ролика (название, преимущества, цены, контакты, призыв)."""

import ipaddress
import logging
import re
import socket
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

import ai
import photos

log = logging.getLogger("motionbot.site")
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh) MotionBot/1.0"}


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text, self.images, self.meta, self.title = [], [], {}, ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = a.get("property") or a.get("name")
            if key and a.get("content"):
                self.meta[key.lower()] = a["content"]
        elif tag == "img":
            src = a.get("src") or a.get("data-src")
            if src and not src.startswith("data:"):
                self.images.append(src)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip and data.strip():
            self.text.append(data.strip())


def check_public(url: str):
    """Ссылку присылает кто угодно: не даём через бота читать внутренние адреса сервера.
    shortcut: имя резолвится ещё раз при запросе (DNS rebinding), закрывать, если рядом появятся сервисы без пароля."""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("это не ссылка на сайт")
    for info in socket.getaddrinfo(u.hostname, None):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise ValueError("этот адрес недоступен")


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str):
    check_public(url)
    return urllib.request.build_opener(_SafeRedirect).open(urllib.request.Request(url, headers=HEADERS), timeout=20)


def read_site(url: str) -> dict:
    """Скачивает страницу. Возвращает {title, description, text, images, phones}."""
    with _open(url) as r:
        html = r.read(3_000_000).decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    p = _Parser()
    p.feed(html)
    images = []
    for src in [p.meta.get("og:image", "")] + p.images:
        if src:
            full = urllib.parse.urljoin(url, src)
            if full not in images and not re.search(r"(logo|icon|sprite|pixel|\.svg|\.gif)", full, re.I):
                images.append(full)
    text = re.sub(r"\s+", " ", " ".join(p.text))
    return {
        "title": p.meta.get("og:title") or p.title.strip(),
        "description": p.meta.get("og:description") or p.meta.get("description", ""),
        "text": text[:20000],
        "images": images[:10],
        "phones": list(dict.fromkeys(re.findall(r"\+?[78][\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}", text)))[:3],
    }


def download_images(urls: list[str], dest: Path, limit: int = 3) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    result = []
    for i, url in enumerate(urls):
        if len(result) >= limit:
            break
        raw, out = dest / f"site_raw_{i}", dest / f"site_{i}.jpg"
        try:
            with _open(url) as r:
                raw.write_bytes(r.read(10_000_000))
            photos.to_jpg(raw, out)
            if out.stat().st_size > 15_000:  # совсем маленькие картинки — это иконки
                result.append(out)
        except Exception as e:
            log.warning("Картинка с сайта не скачалась %s: %s", url, e)
        finally:
            raw.unlink(missing_ok=True)
    return result


def study(url: str, workdir: Path) -> dict:
    """Изучает сайт. С ИИ — вытаскивает факты, без ИИ — берёт заголовок и описание страницы."""
    page = read_site(url)
    facts = {"name": page["title"], "about": page["description"], "key_points": [], "prices": [],
             "contacts": page["phones"], "cta": "", "hook": re.split(r"\s[|—–-]\s", page["title"])[0][:60],
             "photo_queries": []}
    if ai.available():
        try:
            found = ai.site_facts(f"{page['title']}\n{page['description']}\n{page['text']}")
            facts.update({k: v for k, v in found.items() if v})
        except Exception as e:
            log.warning("ИИ не разобрал сайт: %s", e)
    facts["images"] = download_images(page["images"], workdir / "photos")
    return facts
