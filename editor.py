"""Монтаж видео: ffmpeg + faster-whisper. Все функции синхронные, бот вызывает их в отдельном потоке."""

import logging
import random
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from config import FFMPEG, FFPROBE, MUSIC_DIR, WHISPER_MODEL

log = logging.getLogger("motionbot.editor")

# Размеры кадра для каждого формата
SIZES = {"9:16": (720, 1280), "1:1": (720, 720), "4:5": (720, 900)}
ASPECTS = ["9:16", "1:1", "4:5", "orig"]
LENGTHS = [0, 60, 30, 15]  # 0 = не обрезать
LANGUAGES = ["auto", "ru", "kk"]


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


def _fmt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def load_audio(path: Path):
    """Достаём звук через ffmpeg (16 кГц, моно) сами, а не через PyAV:
    у новых версий PyAV faster-whisper падает с ошибкой про metadata_errors."""
    import numpy as np

    out = subprocess.run([FFMPEG, "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True)
    if out.returncode != 0:
        raise RuntimeError(f"ffmpeg не смог достать звук:\n{out.stderr.decode(errors='replace')[-800:]}")
    return np.frombuffer(out.stdout, np.int16).astype(np.float32) / 32768.0


def make_srt(path: Path, srt_path: Path, language: str, words_per_line: int = 4) -> int:
    """Распознаёт речь и пишет короткие субтитры (по 3-4 слова, как в Reels). Возвращает число строк."""
    global _whisper
    from faster_whisper import WhisperModel  # импорт тут, чтобы бот стартовал быстро

    if _whisper is None:
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")

    lang = None if language == "auto" else language
    audio = load_audio(path)
    segments, info = _whisper.transcribe(audio, language=lang, word_timestamps=True, vad_filter=True)
    words = [w for seg in segments for w in (seg.words or [])]
    if not words:
        # на тихой записи фильтр тишины (VAD) может выкинуть всю речь, пробуем без него
        log.info("Whisper: с VAD слов нет, пробую без VAD")
        segments, info = _whisper.transcribe(audio, language=lang, word_timestamps=True, vad_filter=False)
        words = [w for seg in segments for w in (seg.words or [])]
    log.info("Whisper: язык=%s (%.0f%%), слов=%d, текст: %s", info.language, info.language_probability * 100,
             len(words), "".join(w.word for w in words)[:300])

    lines, chunk = [], []
    for w in words:
        if chunk and (len(chunk) >= words_per_line or w.start - chunk[-1].end > 0.7):
            lines.append(chunk)
            chunk = []
        chunk.append(w)
    if chunk:
        lines.append(chunk)

    with open(srt_path, "w", encoding="utf-8") as f:
        for i, chunk in enumerate(lines, 1):
            text = "".join(w.word for w in chunk).strip()
            f.write(f"{i}\n{_fmt_time(chunk[0].start)} --> {_fmt_time(chunk[-1].end)}\n{text}\n\n")
    return len(lines)


# ---------- 3. Музыка ----------

def pick_music() -> Path | None:
    tracks = [p for p in MUSIC_DIR.glob("*") if p.suffix.lower() in {".mp3", ".m4a", ".wav", ".ogg"}]
    return random.choice(tracks) if tracks else None


def has_subtitles_filter() -> bool:
    """Есть ли в ffmpeg фильтр subtitles (нужна библиотека libass)."""
    out = run([FFMPEG, "-hide_banner", "-filters"])
    return re.search(r"\ssubtitles\s", out.stdout) is not None


# ---------- Главная функция ----------

def process(src: Path, workdir: Path, opt: EditOptions, on_step=lambda text: None) -> tuple[Path, list[str]]:
    """Возвращает путь к готовому видео и отчёт для пользователя (что сделано)."""
    notes = []
    base = src
    duration = get_duration(src)
    audio = has_audio(src)
    log.info("Монтаж: %s, длина=%.1f сек, звук=%s, опции=%s", src.name, duration, audio, opt)

    if opt.cut_silence and audio:
        on_step("✂️ Убираю паузы...")
        segments = find_speech(src, duration)
        kept = sum(e - s for s, e in segments)
        log.info("Паузы: кусков с речью=%d, остаётся %.1f из %.1f сек", len(segments), kept, duration)
        if segments and kept < duration - 0.5:
            base = workdir / "cut.mp4"
            cut_segments(src, base, segments)
            new_duration = get_duration(base)
            notes.append(f"✂️ Убрано пауз: {duration - new_duration:.1f} сек")
            duration = new_duration
        else:
            notes.append("✂️ Пауз не найдено")

    if opt.max_len and duration > opt.max_len:
        duration = float(opt.max_len)

    subs = False
    if opt.subtitles:
        if not audio:
            notes.append("Субтитры не добавлены: в видео нет звуковой дорожки.")
        elif not has_subtitles_filter():
            raise RuntimeError("В ffmpeg нет фильтра subtitles (нужен libass). Переустанови ffmpeg, см. README.")
        else:
            on_step("💬 Распознаю речь для субтитров...")
            lines = make_srt(base, workdir / "subs.srt", opt.language)
            subs = lines > 0
            if subs:
                notes.append(f"💬 Субтитры: {lines} строк")
            else:
                notes.append("Субтитры не добавлены: не удалось распознать речь. Попробуй выбрать язык кнопкой «🗣 Язык речи».")

    on_step("🎬 Собираю итоговое видео...")
    music = pick_music() if opt.music else None
    if opt.aspect in SIZES:
        notes.append(f"📐 Формат {opt.aspect}")
    if opt.color:
        notes.append("🎨 Цветокоррекция")
    if music:
        notes.append(f"🎵 Музыка: {music.name}")

    # --- видео ---
    if opt.aspect in SIZES:
        w, h = SIZES[opt.aspect]
        # видео по центру, сверху и снизу — размытая копия (вместо чёрных полос)
        vf = (f"[0:v]split[a][b];"
              f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:5[bg];"
              f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2")
    else:
        vf = "[0:v]scale=-2:'min(1280,ih)'"
    if opt.color:
        vf += ",eq=contrast=1.08:saturation=1.3:brightness=0.02,unsharp=5:5:0.5"
    if subs:
        style = "FontName=Arial,FontSize=14,Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,Outline=2,Shadow=1,Alignment=2,MarginV=50"
        vf += f",subtitles=subs.srt:force_style='{style}'"
    if opt.fades:
        vf += f",fade=t=in:st=0:d=0.5,fade=t=out:st={max(duration - 0.5, 0):.2f}:d=0.5"
    vf += ",setsar=1,format=yuv420p[v]"

    # --- звук ---
    inputs = ["-i", str(base.resolve())]
    af = ""
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music.resolve())]
    if audio:
        af = "[0:a]anull"
        if opt.fades:
            af += f",afade=t=in:st=0:d=0.5,afade=t=out:st={max(duration - 0.5, 0):.2f}:d=0.5"
        if music:
            af += "[voice];[1:a]volume=0.15[m];[voice][m]amix=inputs=2:duration=first:normalize=0"
        af += "[aout]"
    elif music:
        af = f"[1:a]volume=0.5,afade=t=out:st={max(duration - 1, 0):.2f}:d=1[aout]"

    graph = vf + (";" + af if af else "")
    out = workdir / "result.mp4"
    cmd = [FFMPEG, "-y", *inputs, "-filter_complex", graph, "-map", "[v]"]
    if af:
        cmd += ["-map", "[aout]", "-c:a", "aac", "-b:a", "128k"]
    cmd += ["-t", f"{duration:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-movflags", "+faststart", out.name]
    log.info("ffmpeg: %s", " ".join(cmd))
    run(cmd, cwd=workdir)  # cwd нужен, чтобы фильтр subtitles нашёл subs.srt (на Windows иначе проблемы с путями)
    log.info("Готово: %s, отчёт: %s", out, notes)
    return out, notes
