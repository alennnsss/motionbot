"""Монтаж видео: ffmpeg + faster-whisper. Все функции синхронные, бот вызывает их в отдельном потоке."""

import hashlib
import json
import logging
import os
import random
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

import ai
import photos as photo_search
import styles
from config import FFMPEG, FFPROBE, FONTS_DIR, MUSIC_DIR, WHISPER_MODEL

log = logging.getLogger("motionbot.editor")

# Размеры кадра для каждого формата
SIZES = {"9:16": (720, 1280), "1:1": (720, 720), "4:5": (720, 900)}
ASPECTS = ["9:16", "1:1", "4:5", "orig"]
LENGTHS = [0, 60, 30, 15]  # 0 = не обрезать

# Субтитры. Цвета в формате ASS: &H00BBGGRR
# цвета и шрифты субтитров — в styles.py
SUB_SIZES = {"S": 11, "M": 14, "L": 18, "XL": 22}
# (Alignment, MarginV). ffmpeg для .srt берёт старую нумерацию SSA: 2 = низ, 10 = центр, 6 = верх
SUB_POSITIONS = {"bottom": (2, 45), "center": (10, 0), "top": (6, 45)}

COLOR_PRESETS = {
    "bright": "eq=contrast=1.08:saturation=1.3:brightness=0.02,unsharp=5:5:0.5",
    "warm": "colorbalance=rs=0.08:gs=0.02:bs=-0.08,eq=saturation=1.15",
    "cold": "colorbalance=rs=-0.06:bs=0.08,eq=saturation=1.05",
    "cinema": "eq=contrast=1.15:saturation=0.9,colorbalance=rs=0.05:bs=-0.04:rh=-0.03:bh=0.05",
    "bw": "hue=s=0,eq=contrast=1.12",
}
MUSIC_VOLUME = {"low": 0.08, "mid": 0.15, "high": 0.3}  # громкость музыки под голосом
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".webm", ".mp4", ".flac"}


@dataclass
class EditOptions:
    # по умолчанию всё выключено: пользователь сам отмечает, что нужно
    cut_silence: bool = False
    subtitles: bool = False
    music: bool = False
    fades: bool = False
    color: bool = False
    aspect: str = "orig"
    max_len: int = 0
    language: str = "auto"
    # настройки субтитров
    sub_color: str = "white"  # ключ из styles.COLORS или свой цвет "#RRGGBB"
    sub_font: str = "Montserrat"
    sub_size: str = "M"
    sub_pos: str = "bottom"
    sub_style: str = "outline"  # outline / box / caps
    sub_words: int = 3
    replacements: list = field(default_factory=list)  # [(было, стало)] — исправления слов в субтитрах
    # музыка
    music_track: str = "random"  # имя файла из music/, "random" или "custom"
    music_volume: str = "mid"
    custom_music: str = ""  # путь к звуку, который прислал клиент
    # цвет
    color_preset: str = "bright"
    # обрезка
    trim_start: float = 0
    trim_end: float = 0
    smart_cut: bool = False  # ИИ выбирает самый интересный кусок длиной max_len
    # фото
    photos: bool = False
    photo_mode: str = "overlay"  # overlay = поверх видео, background = фоном за человеком
    photo_source: str = "user"  # user = пришлёт сам, web = поиск в интернете
    photo_files: list = field(default_factory=list)  # [[путь, ключевое слово], ...]
    # слова-подсказки для распознавания (имена, названия): заполняет бот из словаря
    hotwords: str = ""


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg ошибка:\n{result.stderr[-1500:]}")
    return result


def get_duration(path: Path) -> float:
    out = run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.stdout.strip())


def has_audio(path: Path) -> bool:
    out = run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(out.stdout.strip())


def has_subtitles_filter() -> bool:
    """Есть ли в ffmpeg фильтр subtitles (нужна библиотека libass)."""
    out = run([FFMPEG, "-hide_banner", "-filters"])
    return re.search(r"\ssubtitles\s", out.stdout) is not None


# ---------- 1. Вырезание пауз ----------

def find_speech(path: Path, duration: float, noise_db=-35, min_silence=0.6, pad=0.15) -> list[tuple[float, float]]:
    """Ищет тишину через silencedetect и возвращает куски, которые нужно оставить."""
    out = run([FFMPEG, "-hide_banner", "-i", str(path), "-af",
               f"silencedetect=noise={noise_db}dB:d={min_silence}", "-vn", "-f", "null", "-"])
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", out.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", out.stderr)]
    ends += [duration] * (len(starts) - len(ends))  # тишина до самого конца

    keep, pos = [], 0.0
    for s, e in zip(starts, ends):
        # оставляем немного тишины по краям, чтобы речь не обрывалась
        s, e = max(s + pad, 0), min(e - pad, duration)
        if s > pos + 0.05:
            keep.append((pos, s))
        pos = max(pos, e)
    if duration - pos > 0.05:
        keep.append((pos, duration))
    return keep


def cut_segments(src: Path, dst: Path, segments: list[tuple[float, float]]):
    parts, labels = [], ""
    for i, (s, e) in enumerate(segments):
        parts.append(f"[0:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS[a{i}]")
        labels += f"[v{i}][a{i}]"
    graph = ";".join(parts) + f";{labels}concat=n={len(segments)}:v=1:a=1[v][a]"
    run([FFMPEG, "-y", "-i", str(src), "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", str(dst)])


# ---------- 2. Субтитры ----------

_whisper = None


def load_audio(path: Path):
    """Достаём звук через ffmpeg (16 кГц, моно) сами, а не через PyAV:
    у новых версий PyAV faster-whisper падает с ошибкой про metadata_errors."""
    import numpy as np

    out = subprocess.run([FFMPEG, "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"ffmpeg не смог достать звук:\n{out.stderr.decode(errors='replace')[-800:]}")
    return np.frombuffer(out.stdout, np.int16).astype(np.float32) / 32768.0


def transcribe(path: Path, language: str, hotwords: str = "") -> list[list]:
    """Распознаёт речь. Возвращает слова: [[начало, конец, "слово"], ...]"""
    global _whisper
    from faster_whisper import WhisperModel  # импорт тут, чтобы бот стартовал быстро

    if _whisper is None:
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")

    lang = None if language == "auto" else language
    audio = load_audio(path)
    extra = {"hotwords": hotwords} if hotwords else {}  # подсказки: имена и слова, которые Whisper путает
    segments, info = _whisper.transcribe(audio, language=lang, word_timestamps=True, vad_filter=True, beam_size=5, **extra)
    words = [w for seg in segments for w in (seg.words or [])]
    if not words:
        # на тихой записи фильтр тишины (VAD) может выкинуть всю речь, пробуем без него
        log.info("Whisper: с VAD слов нет, пробую без VAD")
        segments, info = _whisper.transcribe(audio, language=lang, word_timestamps=True, vad_filter=False,
                                             beam_size=5, **extra)
        words = [w for seg in segments for w in (seg.words or [])]
    log.info("Whisper: язык=%s (%.0f%%), слов=%d, текст: %s", info.language, info.language_probability * 100,
             len(words), "".join(w.word for w in words)[:300])
    return [[w.start, w.end, w.word] for w in words]


def _fmt_time(t: float) -> str:
    ms = int(round(max(t, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def apply_replacements(text: str, replacements: list) -> str:
    for old, new in replacements:
        text = re.sub(re.escape(old), new, text, flags=re.IGNORECASE)
    return text


def write_srt(words: list, srt_path: Path, opt: EditOptions, start: float, end: float) -> int:
    """Пишет .srt из слов, сдвигая время на start (если обрезали начало). Возвращает число строк."""
    words = [w for w in words if w[0] >= start - 0.05 and w[0] < end]
    lines, chunk = [], []
    for w in words:
        if chunk and (len(chunk) >= opt.sub_words or w[0] - chunk[-1][1] > 0.7):
            lines.append(chunk)
            chunk = []
        chunk.append(w)
    if chunk:
        lines.append(chunk)

    with open(srt_path, "w", encoding="utf-8") as f:
        for i, chunk in enumerate(lines, 1):
            text = apply_replacements("".join(w[2] for w in chunk).strip(), opt.replacements)
            if opt.sub_style == "caps":
                text = text.upper()
            f.write(f"{i}\n{_fmt_time(chunk[0][0] - start)} --> {_fmt_time(min(chunk[-1][1], end) - start)}\n{text}\n\n")
    return len(lines)


def subtitle_style(opt: EditOptions) -> str:
    align, margin = SUB_POSITIONS[opt.sub_pos]
    try:
        color = styles.to_ass(opt.sub_color)
        outline = "&H00FFFFFF" if styles.is_dark(opt.sub_color) else "&H00000000"  # тёмный текст — светлая обводка
    except ValueError:
        color, outline = "&H00FFFFFF", "&H00000000"
    font = styles.FONT_NAMES.get(opt.sub_font, "MB Montserrat")
    style = [f"FontName={font}", f"FontSize={SUB_SIZES[opt.sub_size]}", "Bold=1",
             f"PrimaryColour={color}", f"Alignment={align}", f"MarginV={margin}"]
    if opt.sub_style == "box":
        style += ["BorderStyle=3", "OutlineColour=&H60000000", "Outline=6", "Shadow=0"]
    else:
        style += ["BorderStyle=1", f"OutlineColour={outline}", "Outline=2", "Shadow=1"]
    return ",".join(style)


# ---------- 3. Музыка ----------

def music_tracks() -> list[Path]:
    return sorted(p for p in MUSIC_DIR.glob("*") if p.suffix.lower() in AUDIO_EXT)


def pick_music(opt: EditOptions) -> Path | None:
    if opt.music_track == "custom":
        return Path(opt.custom_music) if opt.custom_music and Path(opt.custom_music).exists() else None
    tracks = music_tracks()
    chosen = [t for t in tracks if t.name == opt.music_track]
    if chosen:
        return chosen[0]
    return random.choice(tracks) if tracks else None


def download_audio_link(url: str, workdir: Path) -> Path:
    """Скачивает звук по ссылке (TikTok, YouTube, SoundCloud, Instagram...) через yt-dlp."""
    import yt_dlp

    for old in workdir.glob("custom_music.*"):
        old.unlink()
    opts = {
        "format": "bestaudio/best",
        "outtmpl": str(workdir / "custom_music.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": 100 * 1024 * 1024,
        "ffmpeg_location": str(Path(FFMPEG).parent) if "/" in FFMPEG or "\\" in FFMPEG else None,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info.get("duration") and info["duration"] > 20 * 60:
            raise RuntimeError("Звук длиннее 20 минут")
    files = list(workdir.glob("custom_music.*"))
    if not files:
        raise RuntimeError("Не получилось скачать звук по ссылке")
    return files[0]


# ---------- Главная функция ----------

def frame_sizes(path: Path, aspect: str) -> tuple[int, int, tuple[int, int]]:
    """Размер итогового кадра (W, H) и размер, в который вписывается само видео."""
    out = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation",
               "-of", "json", str(path)])
    st = json.loads(out.stdout)["streams"][0]
    w, h = st["width"], st["height"]
    if any(abs(int(d.get("rotation", 0))) == 90 for d in st.get("side_data_list", [])):
        w, h = h, w  # видео с телефона, снятое вертикально
    if aspect in SIZES:
        W, H = SIZES[aspect]
    else:
        scale = min(1.0, 1280 / max(h, 1))
        W, H = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    k = min(W / w, H / h)
    fit = (max(int(w * k) // 2 * 2, 2), max(int(h * k) // 2 * 2, 2))
    return W, H, fit


def overlay_slots(keywords: list[str], length: float, start: float, words: list | None, show: float = 2.5):
    """Когда показывать каждое фото поверх видео: в момент, когда звучит ключевое слово, иначе равномерно."""
    n = len(keywords)
    show = min(show, length / max(n, 1) * 0.8)
    slots = []
    for i, kw in enumerate(keywords):
        a = (i + 0.5) * length / n - show / 2
        if kw and words:
            stem = kw.lower().split()[0][:5]
            hit = next((w[0] - start for w in words if w[2].strip().lower().startswith(stem) and w[0] >= start), None)
            if hit is not None:
                a = hit
        a = max(0.0, min(a, length - show))
        slots.append((a, a + show))
    return slots


def background_slots(n: int, length: float) -> list[tuple[float, float]]:
    """Фоновые фото сменяют друг друга равными кусками."""
    step = length / n
    return [(i * step, (i + 1) * step if i < n - 1 else 1e9) for i in range(n)]


def _cached_cut(src: Path, workdir: Path, duration: float, notes: list) -> Path:
    cut = workdir / "cut.mp4"
    info = workdir / "cut.json"
    if not info.exists():
        segments = find_speech(src, duration)
        kept = sum(e - s for s, e in segments)
        log.info("Паузы: кусков с речью=%d, остаётся %.1f из %.1f сек", len(segments), kept, duration)
        removed = 0
        if segments and kept < duration - 0.5:
            cut_segments(src, cut, segments)
            removed = duration - get_duration(cut)
        info.write_text(json.dumps({"removed": removed}))
    removed = json.loads(info.read_text())["removed"]
    notes.append(f"✂️ Убрано пауз: {removed:.1f} сек" if removed else "✂️ Пауз не найдено")
    return cut if cut.exists() else src


def _cached_words(base: Path, workdir: Path, opt: EditOptions, on_step) -> list:
    key = hashlib.md5(f"{WHISPER_MODEL}|{opt.language}|{opt.hotwords}".encode()).hexdigest()[:8]
    cache = workdir / f"words_{base.stem}_{key}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    on_step("💬 Распознаю речь...")
    words = transcribe(base, opt.language, opt.hotwords)
    cache.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    return words


def smart_clip(base: Path, workdir: Path, opt: EditOptions, on_step, notes: list):
    """ИИ выбирает лучший кусок. Ответ запоминаем, чтобы правки не спрашивали ИИ заново."""
    words = _cached_words(base, workdir, opt, on_step)
    cache = workdir / f"clip_{base.stem}_{opt.max_len}_{len(words)}.json"
    if cache.exists():
        clip = json.loads(cache.read_text())
    elif not ai.available():
        notes.append("🤖 ИИ не запущен (Ollama), поэтому взял начало видео")
        return None
    else:
        on_step("🤖 ИИ выбирает лучший момент...")
        try:
            clip = ai.best_clip(words, opt.max_len)
        except Exception as e:
            log.warning("ИИ не смог выбрать кусок: %s", e)
            clip = None
        cache.write_text(json.dumps(clip))
    if clip:
        notes.append(f"🤖 ИИ выбрал лучший момент: {clip[0]:.0f}–{clip[1]:.0f} сек")
    return clip


def auto_photos(base: Path, workdir: Path, opt: EditOptions, on_step, notes: list, audio: bool):
    """ИИ придумывает фото по смыслу речи, бот находит их в интернете."""
    if not audio:
        return
    if not ai.available():
        notes.append("🤖 Подобрать фото по смыслу может только ИИ (Ollama). Пришли фото или напиши, что найти.")
        return
    words = _cached_words(base, workdir, opt, on_step)
    on_step("🤖 ИИ подбирает фото по смыслу...")
    try:
        ideas = ai.photo_ideas(words)
    except Exception as e:
        log.warning("ИИ не смог подобрать фото: %s", e)
        return
    for i, (query, word) in enumerate(ideas):
        for path in photo_search.search_photos(query, 1, workdir / "photos", 100 + i):
            opt.photo_files.append([str(path), word])


def process(src: Path, workdir: Path, opt: EditOptions, on_step=lambda text: None) -> tuple[Path, list[str]]:
    """Монтирует видео. src и промежуточные файлы в workdir переиспользуются при правках.
    Возвращает путь к готовому видео и отчёт для пользователя (что сделано)."""
    notes = []
    duration = get_duration(src)
    audio = has_audio(src)
    log.info("Монтаж: %s, длина=%.1f сек, звук=%s, опции=%s", src.name, duration, audio, asdict(opt))

    base = src
    if opt.cut_silence and audio:
        on_step("✂️ Убираю паузы...")
        base = _cached_cut(src, workdir, duration, notes)
        duration = get_duration(base)

    # обрезка: сначала начало/конец, потом максимальная длина
    start = min(opt.trim_start, duration)
    end = max(duration - opt.trim_end, start)
    clip = smart_clip(base, workdir, opt, on_step, notes) if opt.smart_cut and opt.max_len and audio else None
    if clip:
        start, end = max(start, clip[0]), min(end, clip[1])
    if opt.max_len:
        end = min(end, start + opt.max_len)
    length = end - start
    if length < 1:
        raise RuntimeError("После обрезки от видео почти ничего не осталось")
    if opt.trim_start or opt.trim_end or (opt.max_len and length < duration):
        notes.append(f"⏱ Длина: {length:.1f} сек")

    words = None
    subs = False
    if opt.subtitles:
        if not audio:
            notes.append("Субтитры не добавлены: в видео нет звуковой дорожки.")
        elif not has_subtitles_filter():
            raise RuntimeError("В ffmpeg нет фильтра subtitles (нужен libass). На macOS: brew install ffmpeg-full")
        else:
            words = _cached_words(base, workdir, opt, on_step)
            lines = write_srt(words, workdir / "subs.srt", opt, start, end)
            subs = lines > 0
            if subs:
                notes.append(f"💬 Субтитры: {lines} строк")
            else:
                notes.append("Субтитры не добавлены: не удалось распознать речь. Попробуй выбрать язык.")

    # --- размеры кадра ---
    W, H, fit = frame_sizes(base, opt.aspect)

    # --- фото ---
    if opt.photos and opt.photo_source == "auto" and not opt.photo_files:
        auto_photos(base, workdir, opt, on_step, notes, audio)
    photos = [Path(p) for p, _ in opt.photo_files if Path(p).exists()] if opt.photos else []
    keywords = [k for p, k in opt.photo_files if Path(p).exists()] if opt.photos else []
    if opt.photos and not photos:
        notes.append("Фото не добавлены: нет ни одной картинки.")
    if photos and words is None and audio and any(keywords):
        words = _cached_words(base, workdir, opt, on_step)  # чтобы фото появлялись, когда о них говорят
    video_src = base
    if photos and opt.photo_mode == "background":
        on_step("🖼 Меняю фон за человеком...")
        slots = background_slots(len(photos), length)
        key = hashlib.md5(json.dumps([str(base), opt.aspect, [str(p) for p in photos], start, length]).encode()).hexdigest()[:8]
        video_src = workdir / f"bg_{key}.mp4"
        if not video_src.exists():
            try:
                import bgswap
                import mediapipe  # noqa: F401
            except ImportError:
                raise RuntimeError("Для фото фоном нужна библиотека mediapipe: pip install mediapipe")
            bgswap.replace_background(base, video_src, (W, H), fit, photos, slots, start, length, on_step)
        notes.append(f"🖼 Фон заменён на фото: {len(photos)} шт.")
    elif photos:
        notes.append(f"🖼 Фото поверх видео: {len(photos)} шт.")

    on_step("🎬 Собираю итоговое видео...")
    music = pick_music(opt) if opt.music else None
    if opt.music and not music:
        notes.append("Музыка не добавлена: трек не найден.")
    if opt.aspect in SIZES:
        notes.append(f"📐 Формат {opt.aspect}")
    if opt.color:
        notes.append("🎨 Цветокоррекция")
    if music:
        notes.append(f"🎵 Музыка: {'твой звук' if opt.music_track == 'custom' else music.stem}")

    # --- входы ffmpeg ---
    # -ss/-t перед -i: ffmpeg берёт только нужный кусок, и время в нём начинается с 0 (как в subs.srt)
    cut = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    inputs = [*cut, "-i", str(base.resolve())]
    vid = aud = 0
    if video_src != base:
        inputs += ["-i", str(video_src.resolve())]  # уже вырезан нужный кусок
        vid = 1
    n_inputs = 1 + (vid > 0)
    overlay_inputs = []
    if photos and opt.photo_mode == "overlay":
        for p in photos:
            inputs += ["-loop", "1", "-t", f"{length:.3f}", "-i", str(p.resolve())]
            overlay_inputs.append(n_inputs)
            n_inputs += 1
    music_idx = None
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music.resolve())]
        music_idx = n_inputs
        n_inputs += 1

    # --- видео ---
    if vid:  # фон уже заменён, кадр готового размера
        vf = f"[{vid}:v]null"
    elif opt.aspect in SIZES:
        # видео по центру, сверху и снизу — размытая копия (вместо чёрных полос)
        vf = (f"[{vid}:v]split[a][b];"
              f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=20:5[bg];"
              f"[b]scale={fit[0]}:{fit[1]}[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
    else:
        vf = f"[{vid}:v]scale={W}:{H}"
    if opt.color:
        vf += "," + COLOR_PRESETS.get(opt.color_preset, COLOR_PRESETS["bright"])
    if overlay_inputs:
        slots = overlay_slots(keywords, length, start, words)
        pw, ph = int(W * 0.72) // 2 * 2, int(H * 0.35) // 2 * 2  # фото не больше трети кадра по высоте
        vf += "[base]"
        last = "base"
        for j, (idx, (a, b)) in enumerate(zip(overlay_inputs, slots)):
            vf += (f";[{idx}:v]scale={pw}:{ph}:force_original_aspect_ratio=decrease,pad=iw+12:ih+12:6:6:white,format=rgba,"
                   f"fade=t=in:st={a:.2f}:d=0.3:alpha=1,fade=t=out:st={max(b - 0.3, a):.2f}:d=0.3:alpha=1[p{j}];"
                   f"[{last}][p{j}]overlay=(W-w)/2:H*0.06:enable='between(t,{a:.2f},{b:.2f})'[o{j}]")
            last = f"o{j}"
        vf += f";[{last}]null"
    if subs:
        fonts_dir = os.path.relpath(FONTS_DIR, workdir).replace("\\", "/")  # относительный путь: без проблем с C: на Windows
        vf += f",subtitles=subs.srt:fontsdir={fonts_dir}:force_style='{subtitle_style(opt)}'"
    if opt.fades:
        vf += f",fade=t=in:st=0:d=0.5,fade=t=out:st={max(length - 0.5, 0):.2f}:d=0.5"
    vf += ",setsar=1,format=yuv420p[v]"

    # --- звук ---
    af = ""
    music_fx = f"afade=t=in:st=0:d=0.5,afade=t=out:st={max(length - 1.5, 0):.2f}:d=1.5"
    if audio:
        af = f"[{aud}:a]anull"
        if opt.fades:
            af += f",afade=t=in:st=0:d=0.5,afade=t=out:st={max(length - 0.5, 0):.2f}:d=0.5"
        if music:
            vol = MUSIC_VOLUME.get(opt.music_volume, 0.15)
            af += (f"[voice];[{music_idx}:a]volume={vol},{music_fx}[m];"
                   f"[voice][m]amix=inputs=2:duration=first:normalize=0")
        af += "[aout]"
    elif music:
        vol = MUSIC_VOLUME.get(opt.music_volume, 0.15) * 4
        af = f"[{music_idx}:a]volume={vol},{music_fx}[aout]"

    graph = vf + (";" + af if af else "")
    out = workdir / "result.mp4"
    cmd = [FFMPEG, "-y", *inputs, "-filter_complex", graph, "-map", "[v]"]
    if af:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-t", f"{length:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-movflags", "+faststart", out.name]
    log.info("ffmpeg: %s", " ".join(cmd))
    run(cmd, cwd=workdir)  # cwd нужен, чтобы фильтр subtitles нашёл subs.srt (на Windows иначе проблемы с путями)
    log.info("Готово: %s, отчёт: %s", out, notes)
    return out, notes
