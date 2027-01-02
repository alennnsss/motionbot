"""Ничего не наезжает друг на друга: субтитры на фото и карточки сверху, субтитры на заголовок; фото не повторяются.
Без сети и ИИ. Запуск: venv/bin/python tools/overlap_check.py"""

import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
import photos  # noqa: E402
import subs  # noqa: E402
import titles  # noqa: E402
from PIL import Image  # noqa: E402

T = Path(tempfile.mkdtemp())
WORDS = "сегодня мы расскажем вам про невероятно удобное приложение которое сэкономит время".split()
LINES = [[[i * 1.5 + j * 0.4, i * 1.5 + j * 0.4 + 0.35, w] for j, w in enumerate(WORDS[i * 3 % 9:][:3])] for i in range(8)]


def sec(t: str) -> float:
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def boxes(path: Path) -> list[tuple[float, float, float, float]]:
    """(начало, конец, верх, низ) каждого слова субтитров."""
    text = path.read_text(encoding="utf-8")
    base = float(re.search(r"Style: Default,[^,]+,(\d+)", text)[1])
    out = []
    for t0, t1, body in re.findall(r"Dialogue: 0,([^,]+),([^,]+),Default,,0,0,0,,(.*)", text):
        ys = re.search(r"\\(?:pos\([\d.-]+,([\d.-]+)\)|move\([\d.-]+,[\d.-]+,[\d.-]+,([\d.-]+))", body)
        y, size = float(ys[1] or ys[2]), float((re.search(r"\\fs(\d+)", body) or [0, base])[1])
        out.append((sec(t0), sec(t1), y - size / 2, y + size / 2))
    return out


checked = 0
for W, H in ((720, 1280), (1080, 1920), (1080, 1080), (1080, 1350)):
    for pos in ("top", "center", "bottom"):
        for anim in subs.ANIMATIONS:
            for size in subs.SUB_SIZES:
                opt = editor.EditOptions(sub_pos=pos, sub_anim=anim, sub_size=size)
                blocked = [(1.0, 3.5, int(H * 0.46)), (7.0, 9.0, int(H * 0.41))]
                facts = [(4.5, 6.5, "31 декабря", "Новый год", [])]
                low = subs.write_ass(T / "s.ass", LINES, opt, W, H, None, facts, blocked=blocked)
                for a, b, top, bottom in boxes(T / "s.ass"):
                    assert top >= -1 and bottom <= H + 1, (W, H, pos, anim, size, top, bottom)
                    for x, y, edge in [*blocked, (*facts[0][:2], low[0])]:
                        assert not (a < y - 0.02 and b > x + 0.02 and top < edge), (W, H, pos, anim, size, a, b, top, edge)
                        checked += 1

# заголовок и нижние субтитры: рисуем каждый вариант и ищем его непрозрачные пиксели (затемнение кадра не мешает) там, где стоят субтитры
W, H = 720, 1280
person = Image.new("RGB", (W, H), "#667788")
for size in ("M", "L", "XL"):
    opt, clash = editor.EditOptions(sub_size=size), {}
    for key, (name, n) in titles.INTROS.items():
        if key in titles.FULL_SCREEN or (size == "XL" and key in titles.LOW):  # на время этих субтитров нет
            continue
        split = [(0, 99, int(H * titles.TOP_SHARE))] if key == "photo_split" else []  # так же делает editor
        subs.write_ass(T / "s.ass", LINES, opt, W, H, blocked=split)
        top, bottom = min(b[2] for b in boxes(T / "s.ass")), max(b[3] for b in boxes(T / "s.ass"))
        sc = titles.Scene(W=W, H=H, text="Три ошибки новичков, которые съедают деньги", accent="#FFD24A", photos=[person] * n, frames=[person] * 6)
        draw = getattr(titles, f"i_{key}")(sc)
        busy = max(sum(v for a, v in enumerate(draw(t).crop((int(W * 0.1), int(top), int(W * 0.9), int(bottom))).getchannel("A").histogram())
                       if a > 200) for t in (0.8, 1.4, 2.0)) / ((bottom - top) * W * 0.8)
        if busy > 0.02:
            clash[key] = round(busy, 2)
    print(size, "заголовки на месте нижних субтитров:", clash or "нет")
    assert not clash, clash

# вертикальный ролик: субтитры и текст фактов не попадают под шапку (14%) и описание (35%) Instagram
for W, H in ((720, 1280), (1080, 1920)):
    for pos in ("top", "center", "bottom"):
        for anim in subs.ANIMATIONS:
            subs.write_ass(T / "s.ass", LINES, editor.EditOptions(sub_pos=pos, sub_anim=anim, sub_size="L"), W, H)
            for _, _, top, bottom in boxes(T / "s.ass"):
                assert top >= H * 0.14 and bottom <= H * 0.655, (W, H, pos, anim, top / H, bottom / H)

# смена крупности: каждая вторая фраза, но не во время маски человека и не под заголовком
sents = [{"i": i, "start": i * 2.0, "end": i * 2.0 + 1.8, "text": "x"} for i in range(6)]
assert editor.punch_spans(sents, 0, 12, [(6.5, 7.0)], 2.6) == [(10.0, 11.8)], editor.punch_spans(sents, 0, 12, [(6.5, 7.0)], 2.6)

# видео-перебивки: вертикальные вперёд, файл — самый лёгкий из тех, кого хватает на 1080p
size = lambda w, h, u: {"width": w, "height": h, "url": u, "thumbnail": u + ".jpg"}
photos._get_json = lambda url, headers=None: {"hits": [
    {"videos": {"large": size(3840, 2160, "wide4k"), "medium": size(1920, 1080, "wide")}},
    {"videos": {"large": size(2160, 3840, "tall4k"), "medium": size(1080, 1920, "tall"), "tiny": size(540, 960, "tiny")}},
    {"videos": {"large": size(0, 0, ""), "tiny": size(540, 960, "small")}}]}
assert photos._pixabay_videos("x", 5) == [("tall4k.jpg", "tall"), ("wide4k.jpg", "wide")], photos._pixabay_videos("x", 5)
photos._get_json = lambda url, headers=None: {"videos": [{"image": "t.jpg", "video_files": [
    {"width": None, "height": None, "link": "hls"}, {"width": 1080, "height": 1920, "link": "hd"}, {"width": 540, "height": 960, "link": "sd"}]}]}
assert photos._pexels_videos("x", 5) == [("t.jpg", "hd")]

# один и тот же запрос: фото разные и внутри ролика, и между роликами
pool = [f"https://x/{i}.jpg" for i in range(20)]
photos.PEXELS_API_KEY, photos.PIXABAY_API_KEY = "k", ""
photos._pexels = lambda q, n: pool[:n]
photos._download = lambda url, out: (out.write_text(url), out)[1]
got = [photos.search_photos("new year", 1, T / "p", i, pick=lambda p: [0])[0].read_text() for i in range(12)]
assert len(set(got)) >= 9 and max(Counter(got).values()) <= 2, got
photos._pexels = lambda q, n: pool[:2]  # фотосток знает только два фото: берём их снова, а не остаёмся ни с чем
assert all(photos.search_photos("rare thing", 1, T / "p", 50 + i, pick=lambda p: [0]) for i in range(5))

# потолок размера: ролик не упирается в лимит Telegram, короткий можно открыть в архиве
for s in (5, 15, 45, 90, 130, 300, 600):
    mb = (editor.bitrate(s) + 192) * s / 8192
    assert mb < editor.MAX_UPLOAD_MB or editor.bitrate(s) == 500, (s, mb)
    assert s > 40 or mb < 20, (s, mb)
print(f"ok: {checked} пар «субтитры и картинка» без наложений, заголовки, разные фото, размер файла")
