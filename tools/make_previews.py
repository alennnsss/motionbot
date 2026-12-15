"""Рисует картинки-примеры шрифтов и цветов субтитров (их бот отправляет в опросе).

Запуск: python tools/make_previews.py  (нужен Pillow: pip install pillow и ffmpeg с libass)
"""

import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from styles import COLORS, FONTS  # noqa: E402
import subs  # noqa: E402
from config import FFMPEG  # noqa: E402

SAMPLE = "Сәлем, Қазақстан! 2026"
OUT = ROOT / "previews"


def fonts_preview():
    row, width = 92, 1000
    img = Image.new("RGB", (width, row * len(FONTS) + 20), (24, 24, 28))
    d = ImageDraw.Draw(img)
    label_font = ImageFont.truetype(str(ROOT / "fonts" / FONTS[0][2]), 26)
    for i, (title, _, file) in enumerate(FONTS):
        y = 10 + i * row
        d.text((24, y + 30), f"{i + 1}", font=label_font, fill=(150, 150, 160))
        font = ImageFont.truetype(str(ROOT / "fonts" / file), 46)
        d.text((80, y + 18), SAMPLE, font=font, fill=(255, 255, 255), stroke_width=2, stroke_fill=(0, 0, 0))
        d.text((width - 20, y + 64), title, font=label_font, fill=(120, 120, 130), anchor="rs")
    img.save(OUT / "fonts.png")


def colors_preview():
    cols, cell_w, cell_h = 4, 250, 120
    rows = (len(COLORS) + cols - 1) // cols
    img = Image.new("RGB", (cols * cell_w, rows * cell_h), (90, 90, 96))
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(str(ROOT / "fonts" / FONTS[0][2]), 40)
    small = ImageFont.truetype(str(ROOT / "fonts" / FONTS[0][2]), 22)
    for i, (title, _, hex_color) in enumerate(COLORS):
        x, y = (i % cols) * cell_w, (i // cols) * cell_h
        rgb = tuple(int(hex_color[j:j + 2], 16) for j in (1, 3, 5))
        dark = sum(rgb) < 200
        d.text((x + cell_w // 2, y + 50), "Сәлем", font=font, fill=rgb, anchor="mm",
               stroke_width=3, stroke_fill=(255, 255, 255) if dark else (0, 0, 0))
        d.text((x + cell_w // 2, y + 98), f"{i + 1}. {title}", font=small, fill=(235, 235, 240), anchor="mm")
    img.save(OUT / "colors.png")


def styles_preview():
    """Готовые стили: рисуем настоящими субтитрами через ffmpeg, как в итоговом видео."""
    cell_w, cell_h, cols = 540, 260, 3
    frame_h = cell_w * 16 // 9  # размер текста как в вертикальном ролике
    keys = list(subs.PRESETS)
    rows = (len(keys) + cols - 1) // cols
    img = Image.new("RGB", (cols * cell_w, rows * (cell_h + 44)), (24, 24, 28))
    d = ImageDraw.Draw(img)
    label = ImageFont.truetype(str(ROOT / "fonts" / FONTS[0][2]), 22)
    words = [[0, 1, "снимаем"], [1, 2, "видео"], [2, 3, "красиво"]]
    with tempfile.TemporaryDirectory() as tmp:
        for i, key in enumerate(keys):
            title, preset = subs.PRESETS[key]
            opt = SimpleNamespace(**preset)
            opt.sub_pos = "center"
            lines = [words] if opt.sub_words > 2 else [words[1:]] if opt.sub_words == 2 else [words[2:]]
            subs.write_ass(Path(tmp, "s.ass"), lines, opt, cell_w, frame_h)
            png = Path(tmp, f"{key}.png")
            fonts = os.path.relpath(ROOT / "fonts", os.path.realpath(tmp))  # /var — симлинк на /private/var
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"gradients=s={cell_w}x{frame_h}:c0=0x2b3a4a:c1=0x6b5f58:x0=0:y0=200:x1={cell_w}:y1=700:speed=0.00001:d=3", "-ss", "2.3",
                            "-vf", f"subtitles=s.ass:fontsdir={fonts},crop={cell_w}:{cell_h}", "-frames:v", "1", png.name],
                           cwd=tmp, check=True)
            x, y = (i % cols) * cell_w, (i // cols) * (cell_h + 44)
            img.paste(Image.open(png), (x, y))
            d.text((x + cell_w // 2, y + cell_h + 22), f"{i + 1}. {title.split(" ", 1)[1]}", font=label,
                   fill=(235, 235, 240), anchor="mm")
    img.save(OUT / "styles.png")


def animations_preview():
    """Короткое зацикленное видео со всеми анимациями субтитров (бот шлёт его как GIF)."""
    cell_w, cell_h, cols = 360, 200, 2
    frame_h = cell_w * 16 // 9
    keys = subs.ANIMATIONS
    words = [[0.3, 0.75, "снимаем"], [0.8, 1.25, "видео"], [1.3, 2.2, "красиво"]]
    label_font = "MB Montserrat"
    with tempfile.TemporaryDirectory() as tmp:
        fonts = os.path.relpath(ROOT / "fonts", os.path.realpath(tmp))  # /var — симлинк на /private/var
        cells = []
        for i, key in enumerate(keys):
            opt = SimpleNamespace(sub_font="Montserrat Medium", sub_color="white", sub_hl_color="yellow", sub_size="M",
                                  sub_style="outline", sub_anim=key, sub_words=3, sub_pos="center")
            ass = Path(tmp, f"{key}.ass")
            subs.write_ass(ass, [words], opt, cell_w, frame_h, {})
            title = subs.ANIMATION_NAMES[key].split(" ", 1)[-1] if key != "none" else subs.ANIMATION_NAMES[key]
            text = ass.read_text(encoding="utf-8")
            text = text.replace("\n\n[Events]", f"\nStyle: Label,{label_font},26,&H00E0E0E0,&H00E0E0E0,&H00000000,"
                                f"&H00000000,-1,0,0,0,100,100,0,0,1,0,0,8,10,10,{(frame_h - cell_h) // 2 + 10},1\n\n[Events]")
            text += f"Dialogue: 3,0:00:00.00,0:00:05.00,Label,,0,0,0,,{i + 1}. {title}\n"
            ass.write_text(text, encoding="utf-8")
            out = Path(tmp, f"{key}.mp4")
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"color=c=0x2b3a4a:s={cell_w}x{frame_h}:r=25:d=2.6",
                            "-vf", f"subtitles={ass.name}:fontsdir={fonts},crop={cell_w}:{cell_h}",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", out.name], cwd=tmp, check=True)
            cells.append(out.name)
        layout = "|".join(f"{(i % cols) * cell_w}_{(i // cols) * cell_h}" for i in range(len(cells)))
        args = sum((["-i", c] for c in cells), [])
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", *args, "-filter_complex",
                        f"xstack=inputs={len(cells)}:layout={layout}:fill=black,format=yuv420p",
                        "-c:v", "libx264", "-crf", "28", "-preset", "slow", "-an", "-movflags", "+faststart",
                        str(OUT / "animations.mp4")], cwd=tmp, check=True)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    fonts_preview()
    colors_preview()
    styles_preview()
    animations_preview()
    print("Готово:", OUT)
