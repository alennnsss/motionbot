"""Все заголовки и финальные слайды: каждый рисуется в трёх форматах, текст виден, в конце заголовок уходит с кадра.
Запуск: venv/bin/python tools/titles_check.py [папка для картинок-раскадровок]"""

import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from PIL import Image, ImageDraw  # noqa: E402

import titles  # noqa: E402

TIMES = {"i": [0, 0.35, 1.2, 2.1, titles.INTRO_SEC - 1 / titles.FPS], "o": [0, 0.4, 1.0, 1.8, titles.OUTRO_SEC - 0.05]}
TEXTS = {(720, 1280): "3 ошибки новичков в рекламе", (720, 720): "Қазақстандағы ең үздік кофейня", (1280, 720): "Пиши «ХОЧУ» в директ"}


def scene(W, H, text, photo=None):
    frames = []
    for i in range(6):  # «кадр ролика»: градиент с силуэтом человека
        img = Image.merge("RGB", [Image.linear_gradient("L").resize((W, H)).point(lambda v, k=k, i=i: 60 + v // 3 + k + i * 8) for k in (10, 25, 45)])
        d = ImageDraw.Draw(img)
        d.ellipse((W * 0.36, H * 0.28, W * 0.64, H * 0.28 + W * 0.36), fill=(214, 170, 140))
        d.rounded_rectangle((W * 0.2, H * 0.52, W * 0.8, H * 1.2), 90, fill=(35, 45, 70))
        frames.append(img)
    return titles.Scene(W, H, text, photos=[Image.open(p) for p in photo or []], frames=frames)


def one(args):
    kind, key, (W, H), photos = args
    sc = scene(W, H, TEXTS[W, H], photos)
    t0 = time.time()
    draw = getattr(titles, f"{kind}_{key}")(sc)
    shots = [draw(t) for t in TIMES[kind]]
    for img in shots:
        assert img.size == (W, H) and img.mode == "RGBA", (key, img.size, img.mode)
    middle = shots[2].getchannel("A").getextrema()
    if kind == "i":
        assert middle[1] > 200, (key, "заголовок не виден")
        left = shots[-1].resize((1, 1), Image.BOX).getpixel((0, 0))[3]
        assert left < 60, (key, W, H, "заголовок не ушёл с кадра", left)
    else:
        assert all(s.getchannel("A").getextrema()[0] == 255 for s in shots), (key, "финал прозрачный")
        assert shots[-1].tobytes() != shots[0].tobytes(), (key, "нет анимации")
    strip = Image.new("RGB", (len(shots) * 180, 180 * H // W))
    for i, img in enumerate(shots):
        back = sc.frames[0].convert("RGBA")
        back.alpha_composite(img)
        strip.paste(back.convert("RGB").resize((180, 180 * H // W)), (i * 180, 0))
    return kind, key, (W, H), round((time.time() - t0) / len(shots) * 1000), strip


if __name__ == "__main__":
    out, photos = Path(sys.argv[1]) if len(sys.argv) > 1 else None, sys.argv[2:]
    assert len(titles.INTROS) == len(titles.OUTROS) == 15
    jobs = [(k, key, size, photos) for size in TEXTS for k, group in (("i", titles.INTROS), ("o", titles.OUTROS)) for key in group]
    with ProcessPoolExecutor(4) as pool:
        done = list(pool.map(one, jobs))
    if out:
        out.mkdir(parents=True, exist_ok=True)
        for size in TEXTS:
            for kind in "io":
                strips = [(key, s) for k, key, sz, _, s in done if (k, sz) == (kind, size)]
                h = strips[0][1].height
                sheet = Image.new("RGB", (900 * 3 + 40, (h + 26) * 5), "#222222")
                for n, (key, s) in enumerate(strips):
                    x, y = (n % 3) * 920, (n // 3) * (h + 26)
                    sheet.paste(s, (x, y + 22))
                    ImageDraw.Draw(sheet).text((x + 4, y + 4), key, fill="white")
                sheet.save(out / f"{kind}_{size[0]}x{size[1]}.png")
    slow = sorted(done, key=lambda d: -d[3])[:5]
    print(f"ok: {len(done)} вариантов; самые медленные, мс на кадр:", [(d[0], d[1], d[2], d[3]) for d in slow])
