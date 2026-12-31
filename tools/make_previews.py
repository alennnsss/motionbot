"""Рисует картинки-примеры шрифтов и цветов субтитров (их бот отправляет в опросе).

Запуск: python tools/make_previews.py [фото человека] [фото для титров...]  (нужен Pillow: pip install pillow и ffmpeg с libass)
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
import bgswap  # noqa: E402
import editor  # noqa: E402
import subs  # noqa: E402
import templates  # noqa: E402
import titles  # noqa: E402
from photos import _cover  # noqa: E402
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
    cell_w, cell_h, cols = 540, 280, 2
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
    cell_w, cell_h, cols = 360, 200, 3
    frame_h = cell_w * 16 // 9
    keys = subs.ANIMATIONS
    words = [[0.3, 0.75, "снимаем"], [0.8, 1.25, "видео"], [1.3, 2.2, "красиво"]]
    label_font = "MB Montserrat"
    with tempfile.TemporaryDirectory() as tmp:
        fonts = os.path.relpath(ROOT / "fonts", os.path.realpath(tmp))  # /var — симлинк на /private/var
        cells = []
        for i, key in enumerate(keys):
            opt = SimpleNamespace(sub_font="Inter Tight", sub_color="white", sub_hl_color="yellow", sub_size="M",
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


def titles_preview(person: Path, pics: list[Path]):
    """Все заголовки и финалы на одном видео с номерами, как на кнопках. person — вертикальное фото человека."""
    W, H, w, h, cols, bar = 540, 960, 216, 384, 5, 34
    face = _cover(Image.open(person).convert("RGB"), W, H)
    label = ImageFont.truetype(str(ROOT / "fonts" / titles.SEMI), 17)
    with tempfile.TemporaryDirectory() as tmp:
        still, clip, mask = Path(tmp, "f.png"), Path(tmp, "f.mp4"), Path(tmp, "m.mkv")
        face.save(still)
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-loop", "1", "-t", "1", "-i", str(still), "-pix_fmt", "yuv420p", str(clip)], check=True)
        bgswap.person_mask(clip, mask, (W, H), 0, 1, [(0, 1)])
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-ss", "0.5", "-i", str(mask), "-frames:v", "1", str(still)], check=True)
        cut = face.convert("RGBA")
        cut.putalpha(Image.open(still).convert("L"))
        head = bgswap.head_top(mask, 0.5) or 0.3
    for prefix, kind, text, sec, name in (("i", titles.INTROS, "3 ошибки новичков", titles.INTRO_SEC, "intros.mp4"),
                                          ("o", titles.OUTROS, "Пиши «ХОЧУ» в директ", titles.OUTRO_SEC, "outros.mp4")):
        sc = titles.Scene(W, H, text, photos=[Image.open(p) for p in pics], frames=[face], head=head)
        draws = [getattr(titles, f"{prefix}_{key}")(sc) for key in kind]
        rows = -(-len(draws) // cols)

        def frame(t):
            sheet = Image.new("RGB", (cols * w, rows * (h + bar)), (18, 18, 20))
            pen = ImageDraw.Draw(sheet)
            for i, (draw, (title, _)) in enumerate(zip(draws, kind.values())):
                img = face.convert("RGBA")
                img.alpha_composite(draw(min(t, sec - 1 / titles.FPS)))
                if draw is draws[0] and prefix == "i":  # «текст за человеком»: человек поверх текста
                    img.alpha_composite(cut)
                x, y = (i % cols) * w, (i // cols) * (h + bar)
                sheet.paste(img.convert("RGB").resize((w - 4, h), Image.LANCZOS), (x + 2, y + bar))
                pen.text((x + w / 2, y + bar / 2), f"{i + 1}. {title}", font=label, fill=(235, 235, 240), anchor="mm")
            return sheet.convert("RGBA")
        (OUT / name).unlink(missing_ok=True)
        titles._encode(frame, sec + 0.5, cols * w, rows * (h + bar), OUT / name,
                       ["-c:v", "libx264", "-crf", "27", "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart"])


def templates_preview(person: Path):
    """Каждый шаблон дизайна живьём: заголовок → субтитры → финал. По ролику на шаблон (приложение) и все вместе (бот)."""
    W, H, talk = 360, 640, 2.8
    (OUT / "templates").mkdir(exist_ok=True)
    face = _cover(Image.open(person).convert("RGB"), W, H)
    say = ["снимаю", "видео", "каждый", "день", "без", "монтажа"]
    start, step = titles.INTRO_SEC, talk / len(say)
    words = [[start + i * step, start + (i + 1) * step, w] for i, w in enumerate(say)]
    clips = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(os.path.realpath(tmp))  # /var — симлинк на /private/var
        fonts = os.path.relpath(ROOT / "fonts", tmp)
        for key, (_, _, settings) in templates.TEMPLATES.items():
            opt = editor.EditOptions()
            templates.apply(opt, key, settings)
            still = tmp / f"{key}.png"
            face.save(still)
            graded = tmp / f"{key}_c.png"
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", str(still), "-vf", editor.COLOR_PRESETS[opt.color_preset],
                            "-frames:v", "1", str(graded)], check=True)
            frame, accent = Image.open(graded).convert("RGB"), titles.color(opt.sub_hl_color, "#FFD24A")
            scene = dict(W=W, H=H, accent=accent, photos=[], frames=[frame] * 4)
            head = titles.intro(opt.hook_style, titles.Scene(text="3 ошибки новичков", **scene), tmp / f"{key}_i.mkv")
            tail = titles.outro(opt.cta_style, titles.Scene(text="Пиши «ХОЧУ» в директ", bg=titles.color(opt.cta_bg, "#111111"), **scene),
                                tmp / f"{key}_o.mp4")
            subs.write_ass(tmp / "s.ass", subs.build_lines(words, opt, 0, 99), opt, W, H)
            out = OUT / "templates" / f"{key}.mp4"
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-loop", "1", "-r", str(titles.FPS), "-t", f"{start + talk}", "-i", str(graded),
                            "-i", str(head), "-i", str(tail), "-filter_complex",
                            f"[0:v]format=yuv420p,subtitles=s.ass:fontsdir={fonts}[b];[b][1:v]overlay=eof_action=pass,setsar=1,format=yuv420p[a];"
                            f"[2:v]setsar=1,format=yuv420p[o];[a][o]concat=n=2:v=1:a=0[v]",
                            "-map", "[v]", "-an", "-c:v", "libx264", "-crf", "28", "-preset", "slow", "-movflags", "+faststart", str(out)],
                           cwd=tmp, check=True)
            clips.append(out)
        label = "MB Montserrat"
        cells = "".join(f"[{i}:v]scale=270:480,drawbox=0:0:270:44:black@0.55:fill,subtitles=n{i}.ass:fontsdir={fonts}[c{i}];" for i in range(len(clips)))
        for i, (title, _, _) in enumerate(templates.TEMPLATES.values()):
            Path(tmp, f"n{i}.ass").write_text(
                "[Script Info]\nPlayResX: 270\nPlayResY: 480\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, Bold, "
                f"Alignment, MarginV\nStyle: L,{label},26,&H00FFFFFF,-1,8,8\n\n[Events]\nFormat: Start, End, Style, Text\n"
                f"Dialogue: 0:00:00.00,0:01:00.00,L,{i + 1}. {title}\n", encoding="utf-8")
        layout = "|".join(f"{(i % 4) * 270}_{(i // 4) * 480}" for i in range(len(clips)))
        subprocess.run([FFMPEG, "-y", "-loglevel", "error", *[x for c in clips for x in ("-i", str(c))], "-filter_complex",
                        cells + "".join(f"[c{i}]" for i in range(len(clips))) + f"xstack=inputs={len(clips)}:layout={layout}:fill=black,format=yuv420p",
                        "-c:v", "libx264", "-crf", "29", "-preset", "slow", "-an", "-movflags", "+faststart", str(OUT / "templates.mp4")],
                       cwd=tmp, check=True)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    if len(sys.argv) > 1:
        titles_preview(Path(sys.argv[1]), [Path(p) for p in sys.argv[2:]])
        templates_preview(Path(sys.argv[1]))
    fonts_preview()
    colors_preview()
    styles_preview()
    animations_preview()
    print("Готово:", OUT)
