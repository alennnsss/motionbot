"""Видео с нуля: ИИ пишет сценарий по описанию клиента, Piper озвучивает, здесь рисуются анимированные сцены.
Получается input.mp4 и готовая расшифровка, дальше ролик идёт в обычный монтаж (editor.process): субтитры, музыка,
вжухи, финальный слайд и правки работают как у присланного видео."""

import importlib.util
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import ai
import editor
import photos
from config import BASE_DIR, CPU_THREADS, FFMPEG, FONTS_DIR
from slides import _color, _fit_text

VOICES_DIR = BASE_DIR / "voices"  # python -m piper_tts.download_voices, см. README и Dockerfile
# ключ: (файл голоса, номер диктора, язык, подпись). Только голоса, которые можно использовать в рекламе:
# русские — CC0, казахский ISSAI — CC BY 4.0. У русских irina и ruslan лицензия неясная или некоммерческая.
VOICES = {"denis": ("ru_RU-denis-medium", None, "ru", "русский, Денис"),
          "dmitri": ("ru_RU-dmitri-medium", None, "ru", "русский, Дмитрий"),
          "kk_m": ("kk_KZ-issai-high", 1, "kk", "казахский, мужской"),
          "kk_f": ("kk_KZ-issai-high", 3, "kk", "казахский, женский")}
W, H, FPS = 720, 1280, 30
LEFT, TOP, BOX_W, BOTTOM = 56, 150, 608, 850  # ниже BOTTOM — субтитры и эмодзи
PAUSE = 0.35  # тишина между сценами
MAX_SCENES, MAX_SAY = 14, 300


def ready() -> bool:
    """Есть всё, чтобы сделать ролик. Проверяем до оплаты: не продаём то, что не сможем собрать."""
    return bool(ai.available() and importlib.util.find_spec("piper_tts")
                and all((VOICES_DIR / f"{v[0]}.onnx").exists() for v in VOICES.values()))


# ---------- сценарий ----------

def _text(v, limit: int) -> str:
    return editor.strip_emoji(" ".join(v.split()))[:limit].strip() if isinstance(v, str) else ""


def _light(color: str) -> float:
    return sum(k * int(color[i:i + 2], 16) for k, i in ((0.299, 1), (0.587, 3), (0.114, 5)))


def _dark(color: str) -> str:
    """Фон всегда тёмный: субтитры белые."""
    k = min(1.0, 38 / max(_light(color), 1))
    return "#" + "".join(f"{int(int(color[i:i + 2], 16) * k):02X}" for i in (1, 3, 5))


def clean(data) -> dict:
    """Ответ ИИ → сценарий, который точно можно нарисовать. Сцена с плохими данными становится обычным текстом."""
    if not isinstance(data, dict):
        raise ValueError("ИИ не написал сценарий")
    scenes = []
    for sc in data.get("scenes") if isinstance(data.get("scenes"), list) else []:
        say = _text(sc.get("say"), MAX_SAY) if isinstance(sc, dict) else ""
        if not re.search(r"\w", say):
            continue
        item = {"type": sc.get("type"), "say": say, "text": _text(sc.get("text"), 60)}
        raw = sc.get("items") if isinstance(sc.get("items"), list) else []
        if item["type"] == "photo":
            item["query"] = _text(sc.get("query"), 80)
            ok = item["query"]
        elif item["type"] == "number":
            item["value"] = _text(sc.get("value"), 14)
            ok = re.search(r"\d", item["value"])
        elif item["type"] == "list":
            item["items"] = [t for t in (_text(x, 45) for x in raw) if t][:4]
            ok = len(item["items"]) >= 2
        elif item["type"] == "bars":
            item["items"] = [[_text(x.get("label"), 28), x["value"]] for x in raw if isinstance(x, dict)
                             and _text(x.get("label"), 28) and type(x.get("value")) in (int, float) and 0 < x["value"] < 1e12][:4]
            item["unit"] = _text(sc.get("unit"), 6)
            ok = len(item["items"]) >= 2
        else:
            ok = False
        if not ok:
            item = {"type": "title", "say": say, "text": item["text"]}
        item["text"] = item["text"] or ("" if ok else " ".join(say.split()[:6]).strip(" ,.:;—-"))
        scenes.append(item)
    if len(scenes) < 3:
        raise ValueError("ИИ написал слишком короткий сценарий")
    voice, accent = data.get("voice"), _color(data.get("accent"), "#F2B85C")
    return {"title": _text(data.get("title"), 80) or "Ролик", "voice": voice if voice in VOICES else "denis",
            "bg": _dark(_color(data.get("bg"), "#14181F")), "accent": accent if _light(accent) > 110 else "#F2B85C",
            "cta": _text(data.get("cta"), 80), "scenes": scenes[:MAX_SCENES]}


def write(brief: str, script: dict | None = None, change: str = "") -> dict:
    """Новый сценарий по описанию или переделка готового по просьбе клиента."""
    return clean(ai.video_script(brief, {k: v[3] for k, v in VOICES.items()}, script, change))


def seconds(script: dict) -> float:
    """Примерная длина ролика: диктор читает около 14 знаков в секунду."""
    return sum(len(s["say"]) / 14 + PAUSE for s in script["scenes"]) + (3 if script["cta"] else 0)


def options(script: dict) -> editor.EditOptions:
    return editor.EditOptions(
        auto="done", aspect="9:16", subtitles=True, sub_keywords=True, music=True, music_track="ai", sfx=True, sfx_track="ai",
        language=VOICES[script["voice"]][2], sub_hl_color=script["accent"], photo_style="full",
        cta=bool(script["cta"]), cta_text=script["cta"], cta_bg=script["bg"])


# ---------- озвучка ----------

def _speak(script_file: str, out: str):
    """Отдельный процесс (см. конец файла): после него память модели возвращается серверу."""
    from piper_tts import PiperVoice, SynthesisConfig
    script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    name, speaker, _, _ = VOICES[script["voice"]]
    voice = PiperVoice.load(VOICES_DIR / f"{name}.onnx")
    for i, sc in enumerate(script["scenes"]):
        with wave.open(str(Path(out) / f"say_{i}.wav"), "wb") as f:
            voice.synthesize_wav(sc["say"], f, SynthesisConfig(speaker_id=speaker, sentence_silence=0.2))


def speak(script: dict, workdir: Path):
    """Озвучка каждой сцены: say_0.wav, say_1.wav..."""
    file = workdir / "script.json"
    file.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    code = subprocess.run([sys.executable, __file__, str(file), str(workdir)], timeout=900).returncode
    if code != 0:
        raise RuntimeError(f"не получилось озвучить текст (код {code})")  # подробности уже в логе


def join_voice(script: dict, workdir: Path) -> tuple[Path, list[float], list[list]]:
    """Склеивает озвучку. Возвращает файл, длину каждой сцены и слова со временем, как у Whisper.
    shortcut: время слова внутри сцены — по числу букв; если субтитры заметно разойдутся с голосом, взять время у Whisper."""
    parts, lengths, words, pos = [], [], [], 0.0
    rate = 0
    for i, sc in enumerate(script["scenes"]):
        with wave.open(str(workdir / f"say_{i}.wav"), "rb") as f:
            rate, data = f.getframerate(), np.frombuffer(f.readframes(f.getnframes()), np.int16)
        loud = np.flatnonzero(np.abs(data.astype(np.int32)) > 300)
        if not len(loud):
            raise RuntimeError(f"голос промолчал: «{sc['say'][:60]}»")
        data = data[loud[0]:loud[-1] + 1]
        dur, t = len(data) / rate, pos
        tokens = sc["say"].split()
        total = sum(len(w) + 1 for w in tokens)
        for w in tokens:
            end = t + dur * (len(w) + 1) / total
            words.append([round(t, 3), round(end, 3), " " + w])
            t = end
        frames = round((dur + PAUSE) * FPS)  # сцена — целое число кадров, иначе картинка уползает от голоса
        silence = round(frames / FPS * rate) - len(data)
        parts += [data, np.zeros(max(silence, 0), np.int16)]
        lengths.append(frames / FPS)
        pos += frames / FPS
    out = workdir / "voice.wav"
    with wave.open(str(out), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(np.concatenate(parts).tobytes())
    return out, lengths, words


# ---------- анимация ----------

BOLD, MEDIUM = "Montserrat.ttf", "MontserratMedium.ttf"


def _ease(t: float, start: float, dur: float) -> float:
    """0 → 1 с мягким торможением."""
    return 1 - (1 - min(max((t - start) / dur, 0), 1)) ** 3


def _font(file: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS_DIR / file), size)


def _layer(text: str, font: ImageFont.FreeTypeFont, color: str) -> Image.Image:
    x0, y0, x1, y1 = font.getbbox(text)
    img = Image.new("RGBA", (int(x1) + 4, int(sum(font.getmetrics())) + 4))
    ImageDraw.Draw(img).text((0, 0), text, font=font, fill=color)
    return img


def _put(frame: Image.Image, img: Image.Image, x: float, y: float, p: float):
    """Выезжает снизу и проявляется: p — от 0 до 1."""
    if p <= 0:
        return
    mask = img.getchannel("A")
    frame.paste(img.convert("RGB"), (int(x), int(y + (1 - p) * 46)), mask if p >= 1 else mask.point(lambda a: int(a * p)))


def _block(text: str, file: str, size: int, color: str, height: int, accent: str | None = None, width: int = BOX_W) -> tuple[list, int]:
    """Текст слева, по словам: [(слой, x, y)] и высота блока. accent — цвет самого длинного слова."""
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    joined, font = _fit_text(d, text, file, width, height, size)
    key = max(text.split(), key=len) if accent else None
    step, out = int(font.size * 1.2), []
    for n, line in enumerate(joined.split("\n")):
        x = 0.0
        for w in line.split():
            out.append((_layer(w, font, accent if w == key else color), x, n * step))
            x += d.textlength(w + " ", font=font)
    return out, step * len(joined.split("\n"))


def _count(value: str, p: float) -> str:
    """«12 000 ₸» на доле p пути: число растёт, остальное на месте."""
    m = re.search(r"\d+(?:[  ]\d{3})*(?:[.,]\d+)?", value)
    if p >= 1:
        return value
    raw = re.sub(r"[  ]", "", m.group()).replace(",", ".")
    digits = len(raw.split(".")[1]) if "." in raw else 0
    now = f"{float(raw) * p:,.{digits}f}".replace(",", " ") if re.search(r"[  ]", m.group()) else f"{float(raw) * p:.{digits}f}"
    return value[:m.start()] + (now.replace(".", ",") if "," in m.group() else now) + value[m.end():]


def _push(img: Image.Image, z: float) -> Image.Image:
    """Медленный наезд, чтобы сцена не замирала: z — какую долю кадра срезать с каждого края."""
    return img.resize((W, H), Image.BILINEAR, box=(W * z, H * z, W * (1 - z), H * (1 - z)))


def painter(sc: dict, script: dict, dur: float, photo: Path | None):
    """Функция «секунда сцены → кадр». Всё тяжёлое (шрифты, фото) готовим один раз."""
    accent, white, soft = script["accent"], "#FFFFFF", "#C9CED6"
    if photo:
        with Image.open(photo) as src:
            back = photos._cover(src.convert("RGB"), W, H)
        shade = Image.linear_gradient("L").resize((W, H)).point(lambda v: max(0, int((v - 80) * 1.2)))  # темнее к низу
        back.paste(Image.new("RGB", (W, H), "#000000"), mask=shade)
        if sc["text"]:
            back.paste(Image.new("RGB", (W, H), "#000000"), mask=Image.new("L", (W, H), 95))
    else:
        back = Image.new("RGB", (W, H), script["bg"])
        back.paste(Image.new("RGB", (W, H), "#000000"), mask=Image.linear_gradient("L").resize((W, H)).point(lambda v: v // 3))

    kind = "photo" if photo else "title" if sc["type"] == "photo" else sc["type"]
    size = {"photo": 66, "title": 104}.get(kind, 62)
    text = sc["text"] or (" ".join(sc["say"].split()[:6]) if kind == "title" else "")
    head, head_h = _block(text, BOLD, size, white, 560 if kind == "title" else 220,
                          accent if kind == "title" else None) if text else ([], 0)
    items, unit = sc.get("items", []), sc.get("unit", "")
    gap = min(0.7, dur * 0.6 / max(len(items), 1))  # пункты появляются по очереди, пока говорит диктор
    rows = []
    if kind == "list":
        for it in items:
            rows.append(_block(it, MEDIUM, 50, white, 125, width=BOX_W - 30))
    if kind == "bars":
        top = max(v for _, v in items)
        rows = [(_block(label, MEDIUM, 38, soft, 48)[0], v, v / top) for label, v in items]
    number = None
    if kind == "number":
        number = _font(BOLD, 190)
        number = _font(BOLD, int(min(190, 190 * BOX_W / number.getlength(sc["value"]))))

    # содержимое стоит по центру свободной области, а не прибито к верху
    body = {"list": sum(h + 34 for _, h in rows) + 30 if kind == "list" else 0, "bars": len(rows) * 128 + 30,
            "number": 230}.get(kind, 0)
    y0 = BOTTOM - head_h if kind == "photo" else TOP + max(BOTTOM - TOP - head_h - body, 0) // 2

    def draw(t: float) -> Image.Image:
        frame = _push(back, 0.05 * t / dur) if photo else back.copy()
        pen, y = ImageDraw.Draw(frame), y0
        if number:
            s = _count(sc["value"], _ease(t, 0.1, 1.1))
            _put(frame, _layer(s, number, accent), LEFT, y, _ease(t, 0, 0.35))
            y += 230
        for n, (img, x, dy) in enumerate(head):
            _put(frame, img, LEFT + x, y + dy, _ease(t, 0.1 + n * 0.07, 0.4))
        y += head_h + 30
        for n, row in enumerate(rows):
            at = 0.4 + n * gap
            p = _ease(t, at, 0.45)
            if kind == "list":
                if p > 0:  # черта слева растёт вместе с пунктом
                    pen.rectangle((LEFT, y + 4, LEFT + 6, y + 4 + (row[1] - 8) * p), fill=accent)
                for img, x, dy in row[0]:
                    _put(frame, img, LEFT + 30 + x, y + dy, p)
                y += row[1] + 34
            else:
                label, value, share = row
                for img, x, dy in label:
                    _put(frame, img, LEFT + x, y + dy, p)
                grow = _ease(t, at, 0.9)
                if grow > 0:
                    full = 400 * share
                    pen.rounded_rectangle((LEFT, y + 52, LEFT + max(full * grow, 12), y + 96), 6,
                                          fill=accent if share == 1 else soft)
                    shown = f"{value:,}".replace(",", " ").replace(".", ",") + (f" {unit}" if unit else "")
                    _put(frame, _layer(shown, _font(BOLD, 34), white), LEFT + max(full * grow, 12) + 16, y + 52, p)
                y += 128
        return frame if photo else _push(frame, 0.02 * t / dur)

    return draw


def animate(script: dict, lengths: list[float], pics: list, voice: Path, out: Path):
    """Рисует все кадры и отдаёт их ffmpeg. Сцены сменяются сдвигом: новая выталкивает старую."""
    part = out.with_suffix(".part.mp4")
    err = out.with_suffix(".log")
    with open(err, "wb") as log_file:
        ff = subprocess.Popen([FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
                               "-i", "-", "-i", str(voice), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                               "-pix_fmt", "yuv420p", "-threads", CPU_THREADS, "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
                               str(part)], stdin=subprocess.PIPE, stderr=log_file)
        try:
            prev = None
            for i, (sc, dur, pic) in enumerate(zip(script["scenes"], lengths, pics)):
                draw = painter(sc, script, dur, pic)
                for n in range(round(dur * FPS)):
                    frame = last = draw(n / FPS)
                    p = _ease(n / FPS, 0, 0.4)
                    if prev and p < 1:
                        shift, frame = int(p * (H if i % 2 else W)), Image.new("RGB", (W, H))
                        dx, dy = (0, 1) if i % 2 else (1, 0)
                        frame.paste(prev, (-shift * dx, -shift * dy))
                        frame.paste(last, ((W - shift) * dx, (H - shift) * dy))
                    ff.stdin.write(frame.tobytes())
                prev = last
            ff.stdin.close()
            code = ff.wait(timeout=600)
        except BrokenPipeError:
            code = ff.wait(timeout=60)
        finally:
            if ff.poll() is None:
                ff.kill()
                ff.wait()
    if code != 0:
        raise RuntimeError(f"ffmpeg ошибка:\n{err.read_text(errors='replace')[-800:]}")
    part.rename(out)  # недописанный файл не должен сойти за готовый при повторе


def build(script: dict, workdir: Path, opt: editor.EditOptions, on_step=lambda text: None) -> Path:
    """Сценарий → input.mp4 и расшифровка для субтитров."""
    on_step("🎙 Озвучиваю текст...")
    speak(script, workdir)
    voice, lengths, words = join_voice(script, workdir)

    on_step("🖼 Подбираю картинки...")
    mine = [p for p, _ in opt.photo_files if Path(p).suffix.lower() not in editor.VIDEO_EXT and Path(p).exists()]
    need = [i for i, sc in enumerate(script["scenes"]) if sc["type"] == "photo"]
    pics: list = [None] * len(script["scenes"])
    for i, p in zip(need, mine):  # сначала фото клиента, по порядку
        pics[i] = Path(p)
    empty = [i for i in need if not pics[i]]
    found = editor.parallel(lambda i: photos.search_photos(script["scenes"][i]["query"], 1, workdir / "scenes", i,
                                                           check=editor.photo_check(script["scenes"][i]["query"])), empty)
    for i, paths in zip(empty, found):
        pics[i] = paths[0] if paths else None  # не нашли — сцена станет текстовой

    on_step("✨ Рисую анимацию...")
    out = workdir / "input.mp4"
    animate(script, lengths, pics, voice, out)
    # текст мы знаем точно, распознавать речь не нужно
    editor.words_cache(out, workdir, opt, "").write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    used = {str(p) for p in pics if p}
    opt.photo_files = [f for f in opt.photo_files if f[0] not in used]  # что не поместилось в сцены, покажет обычный монтаж
    opt.photos = bool(opt.photo_files)
    return out


if __name__ == "__main__":
    _speak(*sys.argv[1:])
