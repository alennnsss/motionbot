"""Монтаж видео: ffmpeg + faster-whisper. Все функции синхронные, бот вызывает их в отдельном потоке."""

import base64
import functools
import hashlib
import json
import logging
import os
import random
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PIL import Image

import ai
import bgswap
import motion
import photos as photo_search
import slides
import styles
import subs
import terms
import titles
from config import (ASR_ENGINE, BASE_DIR, FFMPEG, CPU_THREADS, FFPROBE, FONTS_DIR, GIGAAM_MODEL, GIGAAM_REVISION, MAX_UPLOAD_MB, MUSIC_DIR,
                    SFX_DIR, WHISPER_MODEL)

log = logging.getLogger("motionbot.editor")

# Размеры кадра для каждого формата; в хорошем качестве — в SHARP раз больше (1080p)
SHARP = 1.5
SIZES = {"9:16": (720, 1280), "1:1": (720, 720), "4:5": (720, 900)}
ASPECTS = ["9:16", "1:1", "4:5", "orig"]
LENGTHS = [0, 60, 30, 15]  # 0 = не обрезать

COLOR_PRESETS = {
    "bright": "eq=contrast=1.06:saturation=1.16:brightness=0.02,unsharp=5:5:0.3",
    "warm": "colorbalance=rs=0.08:gs=0.02:bs=-0.08,eq=saturation=1.15",
    "cold": "colorbalance=rs=-0.06:bs=0.08,eq=saturation=1.05",
    "cinema": "eq=contrast=1.15:saturation=0.9,colorbalance=rs=0.05:bs=-0.04:rh=-0.03:bh=0.05",
    "bw": "hue=s=0,eq=contrast=1.12",
}
MUSIC_VOLUME = {"low": 0.08, "mid": 0.15, "high": 0.3}  # громкость музыки под голосом
SFX_VOLUME = {"low": 0.25, "mid": 0.45, "high": 0.7}  # громкость вжухов
MIX_LAYOUTS = ["behind", "full", "card", "top"]  # «вперемешку»: раскладки фото по очереди
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}  # перебивки могут быть видео
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".webm", ".mp4", ".flac"}


@dataclass
class EditOptions:
    # по умолчанию всё выключено: пользователь сам отмечает, что нужно
    template: str = ""  # название выбранного шаблона дизайна (templates.py)
    locked: list = field(default_factory=list)  # что задал шаблон: «ИИ смонтирует всё сам» это не меняет
    auto: str = ""  # "run" = ИИ сам выберет весь монтаж, "done" = уже выбрал (дальше обычные настройки и правки)
    cut_silence: bool = False
    subtitles: bool = False
    music: bool = False
    fades: bool = False
    color: bool = False
    aspect: str = "orig"
    reframe: bool = False  # горизонтальное видео в вертикальный кадр: обрезать по человеку, а не ставить на размытый фон
    max_len: int = 0
    language: str = "auto"
    sub_lang: str = ""  # перевод субтитров: "" = на языке речи, "ru" / "kk" / "en"
    # настройки субтитров
    sub_color: str = "white"  # ключ из styles.COLORS или свой цвет "#RRGGBB"
    sub_font: str = "Inter Tight"
    sub_size: str = "M"
    sub_pos: str = "bottom"
    sub_style: str = "outline"  # outline / caps
    sub_words: int = 4
    sub_anim: str = "clean"  # subs.ANIMATIONS
    sub_hl_color: str = "#FFD24A"  # цвет подсветки слов, он же акцент заголовка и финала
    sub_keywords: bool = False  # ИИ выделяет ключевые слова цветом
    sub_emotions: bool = True  # ИИ находит эмоциональные слова, они анимируются по эмоции (subs.EMOTIONS)
    replacements: list = field(default_factory=list)  # [(было, стало)] — исправления слов в субтитрах, заголовке и финале
    asked_fixes: list = field(default_factory=list)  # исправления из последней правки: не нашли слово — скажем об этом
    sub_lines: list = field(default_factory=list)  # строки из редактора субтитров: [[[начало, конец, слово, выделение], ...], ...]
    sub_lines_key: list = field(default_factory=list)  # для какой нарезки и раскладки они сделаны (subs_key)
    # музыка
    music_track: str = "random"  # имя файла из music/, "random", "ai" или "custom"
    music_volume: str = "mid"
    custom_music: str = ""  # путь к звуку, который прислал клиент
    # звуковые эффекты: вжух на появление фото, щелчок на заголовок и карточки
    sfx: bool = False
    sfx_track: str = "random"  # имя файла из sfx/whoosh/, "random" или "ai" (ИИ выбирает звук и моменты)
    sfx_volume: str = "mid"
    # цвет
    color_preset: str = "bright"
    # обрезка
    trim_start: float = 0
    trim_end: float = 0
    smart_cut: bool = False  # ИИ выбирает самый интересный кусок длиной max_len
    # фото
    photos: bool = False
    photo_mode: str = "overlay"  # overlay = поверх видео (как — photo_style), background = за человеком, mix = вперемешку
    photo_source: str = "user"  # user = пришлёт сам, web = поиск в интернете
    photo_files: list = field(default_factory=list)  # [[путь, ключевое слово], ...]
    photo_style: str = "card"  # card = карточка сверху, top = верхняя половина кадра, full = на весь экран
    term_images: bool = False  # сам показывать картинку, когда звучит «C++», «Python», «Алматы»...
    # фишки
    punch: bool = False  # смена крупности на каждой второй фразе: склейки после вырезанных пауз не «прыгают»
    remove_fillers: bool = False  # вырезать «э-э», «ну», «короче»
    hook: bool = False  # заголовок в первые секунды
    hook_text: str = ""  # пусто = придумает ИИ или возьмём первую фразу
    hook_style: str = "auto"  # titles.INTROS; "auto" = по тексту, после монтажа здесь выбранный вариант
    intro_ref: str = ""  # картинка-пример: вместо готового варианта — слайд на весь экран в таком же стиле
    audio_clean: bool = False  # шумоподавление и выравнивание громкости
    ai_plan: bool = False  # ИИ сам ставит перебивки по смыслу речи
    facts: bool = False  # дата, цена, важное название звучат — появляются крупно над человеком, с анимацией
    cta: bool = False  # завершающий слайд
    cta_text: str = ""  # пусто = придумает ИИ
    cta_style: str = "auto"  # titles.OUTROS
    cta_bg: str = "black"
    cta_ref: str = ""  # картинка-пример финального слайда
    logo_file: str = ""  # логотип клиента на финальном слайде
    # слова-подсказки для распознавания (имена, названия): заполняет бот из словаря
    hotwords: str = ""


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    if cmd[0] == FFMPEG:  # потоки ограничены у каждого входа, у фильтров и у выхода (последний аргумент — выходной файл)
        th = ["-threads", CPU_THREADS]
        cmd = [FFMPEG, "-filter_complex_threads", CPU_THREADS,
               *[y for x in cmd[1:-1] for y in ((*th, x) if x == "-i" else (x,))], *th, cmd[-1]]
    # timeout: зависший на битом файле ffmpeg иначе остановил бы очередь для всех
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg ошибка:\n{result.stderr[-1500:]}")
    return result


def get_duration(path: Path) -> float:
    out = run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(out.stdout.strip())


def shrink(path: Path, max_mb: float) -> Path:
    """Ролик больше лимита Telegram — пережимаем под нужный размер, а не выбрасываем готовый монтаж."""
    kbit = int(max_mb * 0.93 * 8192 / get_duration(path)) - 128
    out = path.with_name("result_small.mp4")
    run([FFMPEG, "-y", "-i", str(path), "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbit}k", "-maxrate", f"{kbit}k",
         "-bufsize", f"{kbit * 2}k", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(out)])
    return out


def bitrate(seconds: float) -> int:
    """Потолок кбит/с для видео: ролик должен пройти лимит Telegram без второго сжатия. Пока качество позволяет, держим его
    до 19 МБ: тяжелее 20 МБ бот не скачает назад, и ролик в архиве приложения не откроется."""
    small, full = (int(mb * 8192 / seconds) - 200 for mb in (19, MAX_UPLOAD_MB * 0.93))
    return max(min(small if small >= 3500 else full, 6000), 500)


def to_sdr(src: Path, workdir: Path, on_step) -> Path:
    """Видео с iPhone часто HDR: без пересчёта цвета в обычном ролике оно бледное и серое."""
    probe = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=color_transfer", "-of", "csv=p=0", str(src)])
    if not re.search("arib-std-b67|smpte2084", probe.stdout):
        return src
    out = workdir / "sdr.mp4"
    if out.exists():
        return out
    on_step("🎨 Перевожу HDR в обычные цвета...")
    part = workdir / "sdr.part.mp4"
    try:
        run([FFMPEG, "-y", "-i", str(src), "-vf", "scale='if(gt(iw,ih),-2,min(1080,iw))':'if(gt(iw,ih),min(1080,ih),-2)',"
             "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:param=0.8:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p",
             "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-c:a", "aac", "-b:a", "192k", str(part)])
    except RuntimeError as e:  # нет фильтра zscale или странный файл: бледный ролик лучше, чем никакого
        log.warning("HDR не пересчитан: %s", str(e)[-300:])
        return src
    part.rename(out)
    return out


def has_audio(path: Path) -> bool:
    out = run([FFPROBE, "-v", "error", "-select_streams", "a", "-show_entries", "stream=index", "-of", "csv=p=0", str(path)])
    return bool(out.stdout.strip())


def concat(parts: list[Path], dst: Path):
    """Склейка нескольких видео в одно: все в кадр первого (с полями), 30 fps, один формат звука."""
    W, H, _ = frame_sizes(parts[0], "orig")
    graph, labels = [], ""
    for i, p in enumerate(parts):
        graph.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,"
                     f"setsar=1,fps=30,format=yuv420p[v{i}]")
        # видео без звука получает тишину своей длины, иначе concat не соберёт дорожку
        graph.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=stereo[a{i}]" if has_audio(p) else
                     f"anullsrc=r=48000:cl=stereo,atrim=duration={get_duration(p):.3f}[a{i}]")
        labels += f"[v{i}][a{i}]"
    graph.append(f"{labels}concat=n={len(parts)}:v=1:a=1[v][a]")
    run([FFMPEG, "-y", *[y for p in parts for y in ("-i", str(p))], "-filter_complex", ";".join(graph),
         "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
         "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)])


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
    from faster_whisper import WhisperModel  # импорт тут, чтобы бот стартовал быстро

    model = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", cpu_threads=int(CPU_THREADS))

    lang = None if language == "auto" else language
    audio = load_audio(path)
    extra = {"hotwords": hotwords} if hotwords else {}  # подсказки: имена и слова, которые Whisper путает
    segments, info = model.transcribe(audio, language=lang, word_timestamps=True, vad_filter=True, beam_size=5, **extra)
    words = [w for seg in segments for w in (seg.words or [])]
    if not words:
        # на тихой записи фильтр тишины (VAD) может выкинуть всю речь, пробуем без него
        log.info("Whisper: с VAD слов нет, пробую без VAD")
        segments, info = model.transcribe(audio, language=lang, word_timestamps=True, vad_filter=False,
                                             beam_size=5, **extra)
        words = [w for seg in segments for w in (seg.words or [])]
    log.info("Whisper: язык=%s (%.0f%%), слов=%d, текст: %s", info.language, info.language_probability * 100,
             len(words), "".join(w.word for w in words)[:300])
    return [[w.start, w.end, w.word] for w in words]


def transcribe_gigaam(path: Path, language: str) -> list[list]:
    """Распознаёт речь моделью GigaAM. Ответ в том же виде, что у Whisper: [[начало, конец, " слово"], ...]"""
    import torch
    from transformers import AutoModel  # импорт тут: тяжёлый, нужен только этому процессу

    torch.set_num_threads(int(CPU_THREADS))
    model = AutoModel.from_pretrained(GIGAAM_MODEL, revision=GIGAAM_REVISION, trust_remote_code=True, language="auto",
                                      device="cpu").eval()
    wav = path.with_name(f"{path.stem}_16k.wav")  # GigaAM читает wav, а исходник — видео
    run([FFMPEG, "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
    try:
        with torch.no_grad():
            result = model.transcribe_longform(str(wav), word_timestamps=True, fr_batch_size=1,
                                               language=None if language == "auto" else language)
    finally:
        wav.unlink(missing_ok=True)
    words = result["e2e"].words  # e2e: с заглавными буквами и знаками препинания, как у Whisper
    log.info("GigaAM: слов=%d, текст: %s", len(words), " ".join(w.text for w in words)[:300])
    return [[w.start, w.end, " " + w.text] for w in words]


# ---------- 3. Музыка ----------

def music_tracks() -> list[Path]:
    return sorted(p for p in MUSIC_DIR.glob("*") if p.suffix.lower() in AUDIO_EXT)


def pick_music(opt: EditOptions) -> Path | None:
    if opt.music_track == "custom":
        return Path(opt.custom_music) if opt.custom_music and Path(opt.custom_music).exists() else None
    tracks = music_tracks()
    chosen = [t for t in tracks if t.name == opt.music_track]
    if not chosen and tracks:
        chosen = [random.choice(tracks)]
        opt.music_track = chosen[0].name  # закрепляем: после правки слова музыка не должна меняться
    return chosen[0] if chosen else None


def sfx_tracks(kind: str = "whoosh") -> list[Path]:
    return sorted(p for p in (SFX_DIR / kind).glob("*") if p.suffix.lower() in AUDIO_EXT)


def pick_sfx(opt: EditOptions, ai_sound: str | None = None) -> Path | None:
    tracks = sfx_tracks()
    chosen = [t for t in tracks if t.name == (ai_sound or opt.sfx_track)]
    if not chosen and tracks:
        chosen = [random.choice(tracks)]
        if opt.sfx_track == "random":  # закрепляем, как и музыку; "ai" выберет сам в следующий раз
            opt.sfx_track = chosen[0].name
    return chosen[0] if chosen else None


@functools.lru_cache(maxsize=64)
def sfx_peak(path: Path) -> float:
    """Через сколько секунд от начала звук самый громкий — так вжух «бьёт» ровно в момент появления фото."""
    import numpy as np
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    data = np.abs(np.frombuffer(raw, np.int16).astype(np.float32))
    if not len(data):
        return 0.0
    env = np.convolve(data, np.ones(400) / 400, mode="same")  # огибающая по 50 мс
    return float(np.argmax(env)) / 8000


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


def download_video_link(url: str, dst: Path, max_mb: int):
    """Видео по ссылке (Google Диск, Яндекс Диск, Dropbox, прямая ссылка) через yt-dlp: в обход лимита Telegram в 20 МБ."""
    import yt_dlp

    opts = {
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "noprogress": True,
        "outtmpl": str(dst.parent / "link.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": max_mb * 1024 * 1024,
        "ffmpeg_location": str(Path(FFMPEG).parent) if "/" in FFMPEG or "\\" in FFMPEG else None,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.extract_info(url, download=True)
    files = [f for f in dst.parent.glob("link.*") if not f.name.endswith(".part")]
    if not files:  # yt-dlp молча пропускает файл больше max_filesize
        raise RuntimeError(f"файл больше {max_mb} МБ или не скачался")
    files[0].rename(dst)


# ---------- Главная функция ----------

def frame_sizes(path: Path, aspect: str, up: float = 1) -> tuple[int, int, tuple[int, int]]:
    """Размер итогового кадра (W, H) и размер, в который вписывается само видео. up — во сколько раз кадр больше обычного."""
    out = run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height:stream_side_data=rotation",
               "-of", "json", str(path)])
    st = json.loads(out.stdout)["streams"][0]
    w, h = st["width"], st["height"]
    if any(abs(int(d.get("rotation", 0))) == 90 for d in st.get("side_data_list", [])):
        w, h = h, w  # видео с телефона, снятое вертикально
    if aspect in SIZES:
        W, H = (int(x * up) for x in SIZES[aspect])
    else:
        scale = min(1.0, 1280 * up / max(h, 1))
        W, H = int(w * scale) // 2 * 2, int(h * scale) // 2 * 2
    k = min(W / w, H / h)
    fit = (max(int(w * k) // 2 * 2, 2), max(int(h * k) // 2 * 2, 2))
    return W, H, fit


def find_spoken(phrase: str, words: list, start: float) -> float | None:
    """Когда от начала куска звучит фраза («подпорная стена»). Целиком не нашлась — ищем первое слово.
    Сравниваем по первым 5 буквам: клиент пишет «дом», а в речи «домом»."""
    norm = lambda s: s.lower().strip(" .,!?:;…«»\"()—-")
    said = [(w[0], norm(w[2])) for w in words if w[0] >= start - 0.05]
    want = [norm(x)[:5] for x in phrase.split() if norm(x)]
    for n in dict.fromkeys((len(want), 1)) if want else ():
        for i in range(len(said) - n + 1):
            if all(said[i + j][1].startswith(want[j]) for j in range(n)):
                return max(said[i][0] - start, 0)
    return None


def overlay_slots(keywords: list[str], length: float, start: float, words: list | None, show: float = 2.5,
                  after: float = 0.0):
    """Когда показывать каждое фото поверх видео: в момент, когда звучит ключевое слово, иначе равномерно.
    after — пока идёт заголовок, фото не ставим. Слоты не накладываются: следующее фото убирает прошлое, если то уже повисело, или ждёт его конца."""
    n = len(keywords)
    show = min(show, length / max(n, 1) * 0.8)
    begins = []
    for i, kw in enumerate(keywords):
        hit = find_spoken(kw, words, start) if kw and words else None
        a = (i + 0.5) * length / n - show / 2 if hit is None else hit
        begins.append(max(min(after, length - 1), min(a, length - show)))
    slots, last = [(0.0, 0.0)] * n, None
    for i in sorted(range(n), key=lambda i: begins[i]):
        a = begins[i]
        if last is not None and a < slots[last][1] + 0.2:
            if a - slots[last][0] >= 1.4:
                slots[last] = (slots[last][0], a - 0.2)
            else:
                a = slots[last][1] + 0.2
        slots[i] = (a, min(a + show, length))
        last = i
    return slots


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


def reframe(base: Path, workdir: Path, aspect: str, notes: list, on_step, up: float = 1) -> Path:
    """Широкое видео в узкий кадр: кадр заполнен целиком, а не полосой на размытом фоне, человек в центре.
    shortcut: одно положение на весь ролик; если человек ходит по кадру — вести рамку за ним по кадрам."""
    W, H, fit = frame_sizes(base, aspect, up)
    if fit[1] >= H * 0.9:  # видео и так почти заполняет кадр
        return base
    dst = workdir / f"reframe_{base.stem}_{aspect.replace(':', 'x')}_{H}.mp4"
    if dst.exists():
        notes.append("🎯 Кадр по человеку")
        return dst
    on_step("🎯 Ищу человека в кадре...")
    duration = get_duration(base)
    times = [duration * (i + 0.5) / 8 for i in range(8)]
    cols = bgswap.person_columns(base, times)
    sw = fit[0] * H / fit[1]  # ширина видео, растянутого на всю высоту кадра
    x = crop_x(cols, W / sw) if cols is not None else None
    if x is None:
        notes.append("🎯 Кадр по человеку не сделал: не нашёл в кадре одного человека, оставил видео целиком")
        return base
    run([FFMPEG, "-y", "-i", str(base), "-vf", f"scale=-2:{H}:flags=lanczos,crop={W}:{H}:(iw-{W})*{x:.4f}:0,setsar=1",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-c:a", "copy", str(dst)])
    notes.append("🎯 Кадр по человеку")
    return dst


def crop_x(cols, share: float) -> float | None:
    """Где поставить рамку шириной share (доля ширины кадра), чтобы в неё попало больше всего человека.
    Возвращает сдвиг от 0 (левый край) до 1 (правый) или None, если человек в рамку не помещается (двое по краям)."""
    n, k = len(cols), max(1, round(len(cols) * share))
    sums = [sum(cols[i:i + k]) for i in range(n - k + 1)]
    best = max(range(len(sums)), key=sums.__getitem__)
    if sums[best] < 0.6:
        return None
    return best / (n - k) if n > k else 0.5


_speech = threading.Lock()  # модель речи занимает до 5 ГБ: два монтажа одновременно распознают по очереди


def words_cache(base: Path, workdir: Path, opt: EditOptions, hot: str) -> Path:
    return workdir / f"words_{base.stem}_{hashlib.md5(f'{ASR_ENGINE}|{WHISPER_MODEL}|{opt.language}|{hot}'.encode()).hexdigest()[:8]}.json"


def _cached_words(base: Path, workdir: Path, opt: EditOptions, on_step) -> list:
    # от подсказок Whisper иногда теряет точки и зацикливается («Жан Жан Жан»): если есть ИИ, имена по словарю правит он (ai_fixes)
    hot = "" if ai.available() or words_cache(base, workdir, opt, "").exists() else opt.hotwords
    cache = words_cache(base, workdir, opt, hot)
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    on_step("💬 Распознаю речь...")
    # отдельный процесс: после него вся память модели возвращается серверу, а если её не хватит — упадёт он, а не бот
    engines = ["gigaam", "whisper"] if ASR_ENGINE == "gigaam" else ["whisper"]
    for engine in engines:
        try:  # timeout, как у ffmpeg: зависшее распознавание остановило бы очередь для всех
            with _speech:
                code = subprocess.run([sys.executable, __file__, str(base), opt.language, hot, str(cache), engine],
                                      timeout=1800).returncode
        except subprocess.TimeoutExpired:
            code = "завис"
        if code == 0:
            return json.loads(cache.read_text(encoding="utf-8"))
        if engine != engines[-1]:
            log.warning("Распознавание %s упало (код %s), распознаю Whisper", engine, code)
    raise RuntimeError(f"не получилось распознать речь (код {code})")  # подробности уже в логе


def smart_clip(base: Path, workdir: Path, opt: EditOptions, on_step, notes: list):
    """ИИ выбирает лучший кусок. Ответ запоминаем, чтобы правки не спрашивали ИИ заново."""
    words = _cached_words(base, workdir, opt, on_step)
    cache = workdir / f"clip_{base.stem}_{opt.max_len}_{len(words)}.json"
    if cache.exists():
        clip = json.loads(cache.read_text())
    elif not ai.available():
        notes.append("🤖 ИИ сейчас недоступен, поэтому взял начало видео")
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
        notes.append("🤖 Подобрать фото по смыслу может только ИИ, а он сейчас недоступен. Пришли фото или напиши, что найти.")
        return
    words = _cached_words(base, workdir, opt, on_step)
    on_step("🤖 ИИ подбирает фото по смыслу...")
    try:
        ideas = ai.photo_ideas(words)
    except Exception as e:
        log.warning("ИИ не смог подобрать фото: %s", e)
        notes.append("🤖 ИИ не ответил, поэтому фото по смыслу не подобрал. Пришли фото сам или попробуй позже.")
        return
    sents = ai.sentences(words)

    def said(word: str) -> str:  # фраза, в которой звучит слово: по ней ИИ сверяет смысл фото
        t = find_spoken(word, words, 0)
        return next((s["text"] for s in sents if t is not None and s["start"] - 0.1 <= t <= s["end"]), word)
    found = parallel(lambda i: photo_search.search_media(ideas[i][0], workdir / "photos", 100 + i,
                                                         photo_pick(ideas[i][0], said(ideas[i][1]))), range(len(ideas)))
    for (query, word), path in zip(ideas, found):
        if path:
            opt.photo_files.append([str(path), word])


def card_for(src: Path, workdir: Path, W: int, H: int, style: str, label: str, sec: float) -> Path:
    """Картинка → живой клип (motion.clip). Делаем один раз на каждую комбинацию."""
    key = hashlib.md5(json.dumps([str(src), W, H, style, label, round(sec, 1)]).encode()).hexdigest()[:10]
    out = workdir / "cards" / f"{key}{'.mkv' if style == 'card' else '.mp4'}"
    if not out.exists():
        out.parent.mkdir(exist_ok=True)
        motion.clip(src, out, W, H, style, label, round(sec, 1) + 0.3)  # запас: клип не должен начаться заново
    return out


def term_overlays(words: list, workdir: Path, opt: EditOptions, W: int, H: int, start: float, length: float,
                  overlays: list, on_step, notes: list, use_ai: bool, cards: list, show: float = 2.0) -> list:
    """Картинки к словам: звучит «C++» — на 2 секунды появляется его логотип. cards — даты и названия, они важнее."""
    if not words:
        notes.append("🧠 Картинки к словам не добавлены: в видео не распознана речь")
        return overlays
    on_step("🧠 Ищу, к каким словам показать картинки...")
    text = "".join(w[2] for w in words)
    items = ai_cached(workdir, f"terms{int(use_ai)}", text + _terms_stamp(),
                      lambda: terms.find_terms(words, use_ai), [])
    shown, result = [], list(overlays)
    for t, label, query in items:
        a = t - start
        if a < 0 or a > length - 1:
            continue
        b = min(a + show, length)
        if any(a < c[1] and c[0] < b for c in cards):
            continue
        clash = [i for i, (_, x, y, _) in enumerate(result) if a < y + 0.1 and b > x - 0.1]
        if clash and all(i >= len(overlays) and a - result[i][1] >= 1.2 for i in clash):
            for i in clash:  # прошлая картинка к слову уже повисела секунду — убираем её раньше
                result[i] = (result[i][0], result[i][1], a - 0.1, result[i][3])
        elif clash:
            continue  # не накладываем на другую картинку
        on_step(f"🧠 Ищу картинку: {label}")
        try:
            path = photo_search.term_image(query, TERMS_CACHE, photo_pick(query, label, logo=True))
        except Exception as e:
            log.warning("Картинка для «%s» не найдена: %s", query, e)
            path = None
        if path:
            layout = name_layout(path, opt)
            result.append((card_for(path, workdir, W, H, layout, label, b - a), a, b, layout))
            shown.append(label)
    result.sort(key=lambda x: x[1])
    notes.append(f"🧠 Картинки к словам: {', '.join(shown)}" if shown else "🧠 Не нашёл, к каким словам показать картинки")
    return result


def name_layout(path: Path, opt: EditOptions) -> str:
    """Картинка с подписью — в верхней половине: на карточке голова закрывала бы и логотип, и слово. На весь экран — только
    фото: под логотипом светлый фон, белые субтитры на нём не видны."""
    with Image.open(path) as img:
        return "full" if opt.photo_mode == "overlay" and opt.photo_style == "full" and not photo_search._is_logo(img) else "top"


def name_overlays(names: list, workdir: Path, opt: EditOptions, W: int, H: int, hook_end: float, overlays: list, media: list,
                  on_step, notes: list) -> list:
    """Название из речи (C++, Алматы, iPhone) — живой картинкой с подписью, а не голым текстом. Картинки нет — не показываем
    ничего: слово и так есть в субтитрах."""
    taken = [(a, b) for _, a, b, _ in overlays] + [(m[2], m[3]) for m in media]
    slots = []
    for a, b, text, _, query in names:
        a = max(a, hook_end)
        if b - a >= 0.8 and not any(a < y + 0.1 and x < b + 0.1 for x, y in taken):
            slots.append((a, b, strip_emoji(text), query))
            taken.append((a, b))
    on_step("🖼 Ищу картинки к названиям...")

    def find(slot):
        try:
            return photo_search.term_image(slot[3], TERMS_CACHE, photo_pick(slot[3], slot[2], logo=True))
        except Exception as e:
            log.warning("Картинка для «%s» не найдена: %s", slot[3], e)
    shown = []
    for (a, b, text, _), path in zip(slots, parallel(find, slots)):
        if path:
            layout = name_layout(path, opt)
            overlays.append((card_for(path, workdir, W, H, layout, text, b - a), a, b, layout))
            shown.append(text)
    if shown:
        notes.append(f"🖼 Названия с картинкой: {', '.join(shown)}")
    return sorted(overlays, key=lambda x: x[1])


PUNCH = 1.1  # во сколько раз крупнее план на каждой второй фразе


def punch_spans(sents: list[dict], start: float, length: float, matte: list, after: float) -> list[tuple[float, float]]:
    """Когда план крупнее: каждая вторая фраза. Не во время вырезанного человека (маска посчитана для обычного плана)
    и не под заголовком."""
    spans = [(max(s["start"] - start, 0), min((sents[i + 1]["start"] if i + 1 < len(sents) else s["end"]) - start, length))
             for i, s in enumerate(sents) if i % 2 and s["text"]]
    return [(a, b) for a, b in spans if b - a >= 0.8 and a >= after and not any(a < y and x < b for x, y in matte)]


def punch_vf(spans: list, W: int, H: int) -> str:
    """Крупный план поверх обычного; точка наезда — верхняя треть, где лицо."""
    on = "+".join(f"between(t,{a:.2f},{b - 0.02:.2f})" for a, b in spans)
    return (f",split[wide][near];[near]scale={int(W * PUNCH) // 2 * 2}:{int(H * PUNCH) // 2 * 2}:flags=lanczos,"
            f"crop={W}:{H}:(iw-{W})/2:(ih-{H})*0.35[close];[wide][close]overlay=0:0:enable='{on}'")


def _terms_stamp() -> str:
    """Поменяли terms.txt — ищем слова заново."""
    return str(int(terms.TERMS_FILE.stat().st_mtime)) if terms.TERMS_FILE.exists() else ""


TERMS_CACHE = BASE_DIR / "cache" / "terms_big"  # найденные картинки к словам, общие для всех видео
FILLERS = re.compile(r"^(э+|э-э+|эм+|м+|мм+|а-а+|ну|короче|типа|как бы|это самое|вот|ммм|енді|яғни)$", re.IGNORECASE)


def subs_key(opt: EditOptions, start: float, end: float) -> list:
    """К чему привязаны строки субтитров: [нарезка — от неё зависит время, раскладка — сколько слов в строке]."""
    return [[opt.cut_silence, opt.remove_fillers, round(start, 1), round(end, 1), opt.sub_lang],
            [opt.sub_words, opt.sub_size, opt.sub_style, opt.sub_anim]]


def clean_text(text: str, replacements: list) -> str:
    """Текст речи без слов-паразитов и с исправлениями слов (для заголовка и описания)."""
    words = [w for w in text.split() if not FILLERS.match(w.strip(" .,!?…").lower())]
    text = " ".join(words)
    text = subs.fix_text(text, replacements)
    return text[:1].upper() + text[1:]


def remove_fillers(base: Path, workdir: Path, words: list, notes: list) -> tuple[Path, list]:
    """Вырезает слова-паразиты. Возвращает новый файл и слова с пересчитанным временем."""
    bad = [(w[0], w[1]) for w in words if FILLERS.match(w[2].strip(" .,!?…").lower())]
    if not bad:
        notes.append("🧹 Слов-паразитов не найдено")
        return base, words
    duration = get_duration(base)
    keep, pos = [], 0.0
    for a, b in bad:
        if a - pos > 0.05:
            keep.append((pos, a))
        pos = max(pos, b)
    if duration - pos > 0.05:
        keep.append((pos, duration))
    key = hashlib.md5(json.dumps([str(base), keep]).encode()).hexdigest()[:8]
    out = workdir / f"clean_{key}.mp4"
    if not out.exists():
        cut_segments(base, out, keep)
    new_words, ki = [], 0
    for w in words:
        if FILLERS.match(w[2].strip(" .,!?…").lower()):
            continue
        while ki < len(keep) and keep[ki][1] <= w[0]:
            ki += 1
        if ki >= len(keep):
            break
        offset = keep[ki][0] - sum(e - s for s, e in keep[:ki])  # сколько вырезано до этого куска
        new_words.append([w[0] - offset, w[1] - offset, w[2]])
    notes.append(f"🧹 Убрано слов-паразитов: {len(bad)}")
    return out, new_words


def ai_fixes(words: list, workdir: Path, opt: EditOptions, on_step) -> list:
    """ИИ проверяет расшифровку по смыслу и словарю. Ответ кэшируем."""
    text = "".join(w[2] for w in words)
    cache = workdir / f"fixes_{hashlib.md5((text + opt.hotwords).encode()).hexdigest()[:8]}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    on_step("🤖 ИИ проверяет текст...")
    try:
        fixes = ai.correct_words(text, opt.hotwords)
    except Exception as e:
        log.warning("ИИ не проверил текст: %s", e)
        fixes = []
    cache.write_text(json.dumps(fixes, ensure_ascii=False), encoding="utf-8")
    return fixes


def ai_cached(workdir: Path, name: str, payload: str, fn, default):
    cache = workdir / f"ai_{name}_{hashlib.md5(payload.encode()).hexdigest()[:8]}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        result = fn()
    except Exception as e:
        log.warning("ИИ (%s) не сработал: %s", name, e)
        return default
    cache.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return result


def parallel(fn, items) -> list:
    """Поиск фото — это ожидание сети и ИИ, а не работа процессора: запросы идут одновременно, порядок сохраняется."""
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(fn, items))


def photo_pick(query: str, said: str = "", logo: bool = False):
    """Выбор лучшего из найденных фото моделью, которая видит. Ошибка — не повод терять фото: берём как нашлось."""
    def pick(paths: list[Path]):
        try:
            return ai.pick_images(paths, query, said, logo)
        except Exception as e:
            log.warning("ИИ не сравнил фото: %s", e)
            return None
    return pick


def plan_frames(base: Path, sents: list[dict], workdir: Path, n: int = 8) -> list[tuple[int, str]]:
    """Кадры из середины фраз (не больше n, равномерно) для плана ИИ: маленькие jpg — ИИ хватает, токенов мало."""
    picked = sents if len(sents) <= n else [sents[round(k * (len(sents) - 1) / (n - 1))] for k in range(n)]
    out = []
    for s in picked:
        jpg = workdir / f"plan_frame_{s['i']}.jpg"
        try:
            run([FFMPEG, "-y", "-ss", f"{(s['start'] + s['end']) / 2:.2f}", "-i", str(base), "-frames:v", "1",
                 "-vf", "scale='if(gt(iw,ih),512,-2)':'if(gt(iw,ih),-2,512)'", "-q:v", "5", str(jpg)])
            out.append((s["i"], base64.b64encode(jpg.read_bytes()).decode()))
        except Exception as e:  # без кадра план всё равно будет, только по тексту
            log.warning("Кадр для плана ИИ не достался: %s", e)
    return out


# Хороший монтаж «говорящей головы»: основа для «ИИ смонтирует всё сам», ИИ меняет её под конкретный ролик
AUTO_BASE = dict(cut_silence=True, remove_fillers=True, subtitles=True, sub_keywords=True,
                 audio_clean=True, hook=True, ai_plan=True, facts=True, aspect="9:16", music=True, music_track="ai",
                 punch=True, sfx=True, sfx_track="ai")
NEED_SPEECH = ["cut_silence", "remove_fillers", "subtitles", "sub_keywords", "ai_plan", "facts", "term_images", "max_len", "punch"]


def phrases(words: list | None, start: float, end: float) -> list[dict]:
    """Фразы куска. Речи нет — пустые отметки через равные промежутки, чтобы ИИ увидел хотя бы кадры."""
    found = [s for s in ai.sentences(words or []) if start <= s["start"] < end]
    step = (end - start) / 4
    return found or [{"i": k, "start": start + k * step, "end": start + (k + 1) * step, "text": ""} for k in range(4)]


def auto_setup(src: Path, workdir: Path, opt: EditOptions, duration: float, audio: bool, on_step, notes: list):
    """«ИИ смонтирует всё сам»: заполняет настройки. То, что клиент уже выбрал сам, не трогаем."""
    default = EditOptions()
    base, words = src, []
    if audio:
        on_step("🤖 Смотрю и слушаю видео...")
        base = _cached_cut(src, workdir, duration, [])
        words = _cached_words(base, workdir, opt, on_step)
    chosen, summary = dict(AUTO_BASE), ""
    if ai.available():
        on_step("🤖 ИИ решает, как смонтировать...")
        length = get_duration(base)
        sents = phrases(words, 0, length)
        data = ai_cached(workdir, "auto", json.dumps(sents, ensure_ascii=False),
                         lambda: ai.auto_settings(sents, plan_frames(base, sents, workdir, 6), length), {})
        chosen.update(ai.clean_auto(data, default))
        summary = data.get("summary")
    if not words:
        chosen.update({k: getattr(default, k) for k in NEED_SPEECH})
    chosen["smart_cut"] = bool(chosen.get("max_len"))
    for k, v in chosen.items():
        if k not in opt.locked and getattr(opt, k) == getattr(default, k):
            setattr(opt, k, v)
    opt.auto = "done"
    notes.append(f"🤖 {summary.strip()[:300]}" if isinstance(summary, str) and summary.strip()
                 else "🤖 ИИ не ответил, поэтому собрал ролик по стандартной схеме")


def ai_music(base: Path, workdir: Path, opt: EditOptions, sents: list[dict], on_step):
    """Трек под смысл ролика. Запоминаем его в настройках, чтобы «другую музыку» меняла именно его."""
    on_step("🤖 ИИ подбирает музыку...")
    names = [t.name for t in music_tracks()]
    track = ai_cached(workdir, "music", json.dumps([names, sents], ensure_ascii=False),
                      lambda: ai.pick_music(names, sents, plan_frames(base, sents, workdir, 4)), None)
    if track:
        opt.music_track = track


def ai_whooshes(workdir: Path, sents: list[dict], start: float, on_step) -> tuple[str | None, list[float]]:
    """Звук и моменты вжухов от начала куска. Чуть раньше фразы: шум поверх первого слога мешает разобрать слово."""
    on_step("🤖 ИИ расставляет вжухи...")
    names = [t.name for t in sfx_tracks()]
    plan = ai_cached(workdir, "sfx", json.dumps([names, sents], ensure_ascii=False),
                     lambda: ai.plan_whooshes(names, sents), {"track": None, "phrases": []})
    return plan["track"], [max(s["start"] - start - 0.08, 0) for s in sents if s["i"] in plan["phrases"]]


WHOOSH_GAP = 5  # секунд между вжухами
INTRO_SEC = titles.INTRO_SEC  # заголовок идёт поверх начала, голос уже звучит: пустая заставка без звука теряет зрителя


def fact_cards(words: list, workdir: Path, opt: EditOptions, start: float, end: float, use_ai: bool, on_step, notes: list):
    """Даты и названия из речи: [(начало, конец, текст, пояснение, что искать для картинки)] от начала куска, по порядку и без наложений."""
    if not words or not use_ai:
        notes.append("🗓 Даты и названия не показал: " + ("ИИ сейчас недоступен" if words else "в видео нет речи"))
        return []
    on_step("🗓 ИИ ищет даты и названия...")
    sents = phrases(words, start, end)
    by_id, result = {s["i"]: s for s in sents}, []
    for i, word, text, note, query in ai_cached(workdir, "facts2", json.dumps(sents, ensure_ascii=False),
                                         lambda: ai.key_facts(sents), []):
        s, stem = by_id[i], (word.lower().split() or [""])[0][:5]
        t = next((w[0] for w in words if stem and s["start"] - 0.05 <= w[0] <= s["end"]
                  and w[2].strip(" «\"(").lower().startswith(stem)), s["start"])
        result.append((max(t - start, 0), min(t - start + 2.4, end - start), text, note, query))
    result.sort()
    # следующая карточка звучит раньше, чем ушла прошлая, — прошлую убираем раньше
    return [(a, min(b, result[i + 1][0] - 0.05) if i + 1 < len(result) else b, text, note, query)
            for i, (a, b, text, note, query) in enumerate(result)]


def ref_slide(kind: str, ref: str, text: str, workdir: Path, W: int, H: int, base: Path, at: float, use_ai: bool,
              on_step, notes: list) -> Path | None:
    """Слайд в стиле примера клиента. None — не получилось, тогда editor ставит обычный."""
    name = "начальный" if kind == "intro" else "финальный"
    if not Path(ref).exists():
        return None
    design = None
    if use_ai:
        on_step(f"🎨 ИИ рисует {name} слайд по примеру...")
        design = ai_cached(workdir, f"slide_{kind}", json.dumps([ref, text, W, H], ensure_ascii=False),
                           lambda: ai.slide_design(ref, text, W, H), None)
    if not design:
        notes.append(f"🎨 Не получилось сделать {name} слайд по примеру, поставил обычный")
        return None
    frame = None
    if design["bg"] == "video":
        frame = workdir / f"slide_{kind}_frame.jpg"
        run([FFMPEG, "-y", "-ss", f"{at:.2f}", "-i", str(base), "-frames:v", "1", "-q:v", "3", str(frame)])
        frame = frame if frame.exists() else None
    notes.append(f"🎨 По твоему примеру: {name} слайд")
    return slides.render(design, workdir / f"slide_{kind}.png", W, H, Path(ref), frame)


def ai_plan(workdir: Path, opt: EditOptions, words, start: float, end: float, use_ai: bool, on_step, notes: list,
            base: Path | None = None):
    """План ИИ → перебивки [(файл, раскладка, начало, конец)] и карточки [(начало, конец, текст, пояснение)], время от начала куска."""
    if not opt.ai_plan:
        return [], []
    if not words:
        notes.append("🎬 Монтаж по плану ИИ нужен звук с речью — его нет")
        return [], []
    if not use_ai:
        notes.append("🤖 Монтаж по плану делает ИИ, он сейчас недоступен")
        return [], []
    sents = [s for s in ai.sentences(words) if start <= s["start"] < end]
    on_step("🤖 ИИ планирует монтаж...")
    frames = plan_frames(base, sents, workdir) if base else []
    plan = ai_cached(workdir, "plan", json.dumps(sents, ensure_ascii=False),
                     lambda: ai.edit_plan(sents, frames), {})
    by_id, length = {s["i"]: s for s in sents}, end - start

    def find(i: int, query: str) -> Path | None:
        said = by_id[i]["text"]
        key = int(hashlib.md5(f"{i} {query}".encode()).hexdigest()[:7], 16)  # при правках фото то же, у разных фраз — разные
        cached = [p for p in (workdir / "plan" / f"clip_{key}.mp4", workdir / "plan" / f"web_{key}_0.jpg") if p.exists()]
        return cached[0] if cached else photo_search.search_media(query, workdir / "plan", key, photo_pick(query, said))

    media = []
    broll = plan.get("broll", [])
    for (i, layout, query), found in zip(broll, parallel(lambda b: find(b[0], b[2]), broll)):
        s = by_id[i]
        if found:
            a = max(s["start"] - start, 0)
            pw, ph, _ = frame_sizes(found, "orig")
            # горизонтальное — в верхнюю половину: на весь экран от него осталась бы треть
            media.append((found, "top" if pw > ph * 1.2 else layout, a, min(a + 3.0, length)))
    cards = [(max(by_id[i]["start"] - start, 0), min(max(by_id[i]["end"], by_id[i]["start"] + 2.0) - start, length), text, "", "")
             for i, text in plan.get("cards", [])]
    notes.append(f"🎬 План ИИ: перебивок {len(media)}" + ("" if opt.facts else f", карточек {len(cards)}"))
    return media, cards


def broll_fit(path: Path, w: int, h: int, tag: str) -> str:
    """Перебивка в прямоугольник w×h. Близкие пропорции — заполняем с обрезкой краёв;
    сильно другие (горизонтальное фото в вертикальный кадр) — целиком поверх размытой копии, чтобы не отрезать половину."""
    pw, ph, _ = frame_sizes(path, "orig")
    if abs((pw / ph) / (w / h) - 1) < 0.5:
        return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    return (f"split[ba{tag}][bb{tag}];[ba{tag}]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:5[bbg{tag}];"
            f"[bb{tag}]scale={w}:{h}:force_original_aspect_ratio=decrease[bfg{tag}];[bbg{tag}][bfg{tag}]overlay=(W-w)/2:(H-h)/2,setsar=1")


def blur_edges(a: float, b: float) -> str:
    """Появление из размытия (и уход в размытие): два шага, сильное и слабое, по 0.08 с.
    shortcut: размытие ступенькой, а не плавно — gblur не меняет силу по времени; плавно — через sendcmd."""
    on = [(a, a + 0.08, 14), (a + 0.08, a + 0.16, 5), (b - 0.16, b - 0.08, 5), (b - 0.08, b, 14)]
    return ",".join(f"gblur=sigma={s}:enable='between(t,{x:.2f},{y:.2f})'" for x, y, s in on)


def strip_emoji(text: str) -> str:
    """В наших шрифтах нет эмодзи — libass нарисует вместо них квадратики."""
    return re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]", "", text).strip()


def frame_vf(opt: EditOptions, W: int, H: int, fit: tuple[int, int]) -> str:
    """Исходник → кадр ролика: размер, размытый фон по краям, цвет. Без него кадры для титров не совпали бы с видео."""
    if opt.aspect in SIZES:
        # видео по центру, сверху и снизу — размытая копия (вместо чёрных полос)
        vf = (f"split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur={W // 36}:5[bg];"
              f"[b]scale={fit[0]}:{fit[1]}:flags=lanczos[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2")
    else:
        vf = f"scale={W}:{H}"
    return vf + ("," + COLOR_PRESETS.get(opt.color_preset, COLOR_PRESETS["bright"]) if opt.color else "")


def title_frames(base: Path, workdir: Path, vf: str, start: float, length: float) -> list[Path]:
    """Шесть кадров ролика без субтитров для заголовка и финала; последний — самый конец."""
    key = hashlib.md5(f"{base}|{vf}|{start}|{length}".encode()).hexdigest()[:8]

    def grab(i: int) -> Path:
        out = workdir / f"still_{key}_{i}.png"
        if not out.exists():
            t = start + (length * (i + 0.5) / 6 if i < 5 else max(length - 0.12, 0))
            run([FFMPEG, "-y", "-ss", f"{t:.3f}", "-i", str(base), "-vf", vf, "-frames:v", "1", str(out)])
        return out
    return [p for p in parallel(grab, range(6)) if p.exists()]


def title_photos(workdir: Path, opt: EditOptions, text: str, n: int, use_ai: bool, on_step) -> list[Path]:
    """Фото для заголовка и финала: сначала присланные клиентом, потом поиск по смыслу текста."""
    mine = [Path(p) for p, _ in opt.photo_files if Path(p).exists() and Path(p).suffix.lower() not in VIDEO_EXT]
    if mine or not use_ai:
        return mine[:n]
    on_step("🖼 Ищу фото для титров...")
    query = ai_cached(workdir, "title_photo", text, lambda: ai.photo_query(text), "")
    folder = workdir / f"title_{hashlib.md5(query.encode()).hexdigest()[:8]}"
    if query and len(list(folder.glob("web_*.jpg"))) < n:
        try:
            photo_search.search_photos(query, n, folder, pick=photo_pick(query, text))
        except Exception as e:
            log.warning("Фото для титров не нашлось: %s", e)
    return sorted(folder.glob("web_*.jpg"))[:n]


def pick_title(kind: dict, style: str, text: str, skip: tuple, workdir: Path, opt: EditOptions, use_ai: bool, on_step,
               notes: list) -> tuple[str, list[Path]]:
    """Вариант титра и фото к нему. Сами выбираем фото-вариант, только если фото нашлись."""
    key = titles.pick(kind, style, text, skip)
    if not kind[key][1]:
        return key, []
    found = title_photos(workdir, opt, text, kind[key][1], use_ai, on_step)
    if not found and style == "auto":
        return titles.pick(kind, style, text, (*skip, *(k for k, v in kind.items() if v[1]))), []
    if not found:
        notes.append(f"🖼 Для варианта «{kind[key][0]}» фото не нашлось, взял кадр из ролика. Пришли своё фото, и я его поставлю")
    return key, found


def title_clip(render, prefix: str, ext: str, key: str, scene: dict, photos: list[Path], frames: list[Path], logo: str,
               workdir: Path) -> Path:
    """Рисует титр один раз: при правке другого он берётся готовым."""
    stamp = json.dumps([key, scene, *map(str, photos), *map(str, frames), logo], ensure_ascii=False)
    out = workdir / f"{prefix}_{hashlib.md5(stamp.encode()).hexdigest()[:8]}{ext}"
    if out.exists():
        return out
    open_all = lambda paths: [Image.open(p).convert("RGB") for p in paths]
    logo_img = Image.open(logo).convert("RGBA") if logo and Path(logo).exists() else None
    return render(key, titles.Scene(**scene, photos=open_all(photos), frames=open_all(frames), logo=logo_img), out)


def process(src: Path, workdir: Path, opt: EditOptions, on_step=lambda text: None) -> tuple[Path, list[str]]:
    """Монтирует видео. src и промежуточные файлы в workdir переиспользуются при правках.
    Возвращает путь к готовому видео и отчёт для пользователя (что сделано)."""
    notes = []
    duration = get_duration(src)
    audio = has_audio(src)
    log.info("Монтаж: %s, длина=%.1f сек, звук=%s, опции=%s", src.name, duration, audio, asdict(opt))
    src = to_sdr(src, workdir, on_step)
    if opt.auto == "run":
        auto_setup(src, workdir, opt, duration, audio, on_step, notes)

    base = src
    if opt.cut_silence and audio:
        on_step("✂️ Убираю паузы...")
        base = _cached_cut(src, workdir, duration, notes)
        duration = get_duration(base)

    words = None
    need_words = audio and (opt.subtitles or opt.remove_fillers or opt.smart_cut or opt.sub_keywords
                            or (opt.hook and not opt.hook_text) or opt.term_images or opt.ai_plan or opt.facts or opt.punch
                            or (ai.available() and ((opt.cta and not opt.cta_text) or (opt.music and opt.music_track == "ai")
                                                    or (opt.sfx and opt.sfx_track == "ai"))))
    if need_words:
        words = _cached_words(base, workdir, opt, on_step)
    if opt.remove_fillers and words:
        on_step("🧹 Убираю слова-паразиты...")
        base, words = remove_fillers(base, workdir, words, notes)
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

    # --- размеры кадра ---
    rate = bitrate(length + (titles.OUTRO_SEC if opt.cta else 0))
    # 1080p, если в исходнике есть что показать, а длина ролика оставляет на это место: иначе вместо чёткости будут квадраты
    up = SHARP if rate >= 2800 and min(frame_sizes(base, "orig", 9)[:2]) >= 700 else 1
    if opt.reframe and opt.aspect in SIZES:
        base = reframe(base, workdir, opt.aspect, notes, on_step, up)
    W, H, fit = frame_sizes(base, opt.aspect, up)

    # --- субтитры, хук, ключевые слова (один файл .ass) ---
    lines, keywords = [], {}
    use_ai = ai.available()
    if words and use_ai and opt.subtitles:
        for fix in ai_fixes(words, workdir, opt, on_step):
            if list(fix) not in [list(r) for r in opt.replacements]:
                opt.replacements.append(tuple(fix))
                notes.append(f"🤖 Исправил «{fix[0]}» → «{fix[1]}»")
    key, edited = subs_key(opt, start, end), False
    if opt.sub_lines and opt.sub_lines_key[:1] != key[:1]:
        opt.sub_lines = []
        notes.append("⚠️ Изменилась обрезка или перевод, поэтому субтитры собраны заново, без ручных правок")
    if opt.subtitles and opt.sub_lines:  # клиент правил строки в редакторе: берём их, а не распознанное
        edited = True
        subs.apply_word_fixes(opt.sub_lines, opt.asked_fixes)
        if opt.sub_lines_key == key:
            lines = [[list(w) for w in ln] for ln in opt.sub_lines]
        else:  # сменили размер или число слов: те же слова раскладываем по строкам заново
            lines = subs.build_lines([w for ln in opt.sub_lines for w in ln], opt, 0, length)
        keywords = {(li, wi): w[3] for li, ln in enumerate(lines) for wi, w in enumerate(ln) if w[3]}
        notes.append(f"💬 Субтитры из редактора, строк: {len(lines)}")
    elif opt.subtitles:
        if not audio:
            notes.append("Субтитры не добавлены: в видео нет звуковой дорожки.")
        elif words:
            lines = subs.build_lines(words, opt, start, end)
            subs.apply_word_fixes(lines, opt.replacements)
            if not lines:
                notes.append("Субтитры не добавлены: не удалось распознать речь. Попробуй выбрать язык.")
            else:
                notes.append(f"💬 Субтитры, строк: {len(lines)}")
    if lines and opt.sub_lang and not edited:
        if not use_ai:
            notes.append("🌐 Субтитры не переведены: перевод делает ИИ, он сейчас недоступен")
        else:
            on_step("🌐 Перевожу субтитры...")
            texts = [" ".join(w[2] for w in ln) for ln in lines]
            done = ai_cached(workdir, f"tr_{opt.sub_lang}", "\n".join(texts), lambda: ai.translate(texts, opt.sub_lang), None)
            if done:
                lines = subs.retime(lines, done)
                notes.append(f"🌐 Субтитры переведены: {ai.LANGS[opt.sub_lang]}")
                subs.apply_word_fixes(lines, opt.replacements)  # клиент правит то, что видит, — слова перевода
            else:
                notes.append("🌐 Субтитры не переведены: ИИ не ответил, оставил язык речи")
    if lines and (opt.sub_keywords or opt.sub_emotions) and not edited:
        if not use_ai:
            if opt.sub_keywords:
                notes.append("🤖 Ключевые слова выделяет ИИ, он не подключён")
        else:
            on_step("🤖 Выделяю ключевые и эмоциональные слова...")
            texts = [" ".join(w[2] for w in ln) for ln in lines]
            # kw3: в ответе больше нет эмодзи, старый кэш не годится
            items = ai_cached(workdir, "kw3", json.dumps(texts, ensure_ascii=False), lambda: ai.keywords(texts), [])
            n_emo = 0
            for li, word, emotion in items:
                if not (opt.sub_emotions and emotion) and not opt.sub_keywords:
                    continue  # ключевые слова выключены — берём только эмоции
                for wi, w in enumerate(lines[li]):
                    if word.lower().strip(".,!?") in w[2].lower():
                        keywords[(li, wi)] = emotion if opt.sub_emotions and emotion else True
                        n_emo += keywords[(li, wi)] is not True
                        break
            if opt.sub_keywords:
                notes.append(f"✨ Ключевые слова: {len(keywords) - n_emo}")
            if n_emo:
                notes.append(f"🎭 Эмоциональных слов с анимацией: {n_emo}")
    (workdir / "lines.json").write_text(json.dumps({"key": key, "duration": length, "lines": [  # для редактора субтитров
        [[*w[:3], keywords.get((li, wi), "")] for wi, w in enumerate(ln)] for li, ln in enumerate(lines)]}, ensure_ascii=False),
        encoding="utf-8")
    hook_text = ""
    if opt.hook:
        hook_text = opt.hook_text
        if not hook_text and words:
            text = "".join(w[2] for w in words if start <= w[0] < end)
            if use_ai:
                on_step("🤖 Придумываю заголовок...")
                try:
                    hook_text = ai.hook_title(text)  # без кэша: пустой текст у готового ролика значит «придумай другой»
                except Exception as e:
                    log.warning("ИИ не придумал заголовок: %s", e)
            if not hook_text:  # без ИИ — первая фраза, без слов-паразитов и с исправлениями
                hook_text = " ".join(clean_text(text, opt.replacements).split()[:6])
        opt.hook_text = hook_text = strip_emoji(subs.fix_text(hook_text, opt.replacements))  # при правках заголовок не меняется
        if hook_text:
            notes.append(f"🪝 Заголовок: {hook_text}")
    intro = (ref_slide("intro", opt.intro_ref, hook_text, workdir, W, H, base, start + length / 3, use_ai, on_step, notes)
             if opt.intro_ref and hook_text else None)
    cta_text = strip_emoji(opt.cta_text)
    if opt.cta and not cta_text:
        text = "".join(w[2] for w in words or [] if start <= w[0] < end)
        if use_ai and text:
            cta_text = strip_emoji(ai_cached(workdir, "cta", text, lambda: ai.cta_title(text), ""))
        cta_text = cta_text or "Подписывайся, дальше ещё интереснее"
    cta_text = subs.fix_text(cta_text, opt.replacements)
    cta_slide = (ref_slide("cta", opt.cta_ref, cta_text, workdir, W, H, base, start + length / 2, use_ai, on_step, notes)
                 if opt.cta and opt.cta_ref else None)
    plan_media, cards = ai_plan(workdir, opt, words, start, end, use_ai, on_step, notes, base)
    if opt.facts:  # свои карточки полнее, чем 1-3 из плана перебивок
        cards = fact_cards(words, workdir, opt, start, end, use_ai, on_step, notes)
    cards = [(a, b, subs.fix_text(text, opt.replacements), subs.fix_text(note, opt.replacements), query) for a, b, text, note, query in cards]
    if opt.asked_fixes:  # слова нет ни в речи, ни в титрах — говорим, а не молча отдаём тот же ролик
        text = " ".join([*(w[2].strip() for w in words or [] if start <= w[0] < end), *(w[2] for ln in lines for w in ln),
                         hook_text, cta_text, *(c[2] for c in cards)]).lower()
        said = lambda w: re.search(rf"(?<!\w){re.escape(w.lower())}{'\\w{0,3}' if len(w) >= 4 else ''}(?!\w)", text)  # как в subs.apply_word_fixes
        for old, new in opt.asked_fixes:
            if not said(old) and not said(new):
                notes.insert(0, f"⚠️ Слова «{old}» в ролике нет. Напиши его так, как оно стоит в субтитрах")
    # --- фото ---
    if opt.photos and opt.photo_source == "auto" and not opt.photo_files:
        auto_photos(base, workdir, opt, on_step, notes, audio)
    photos = [Path(p) for p, _ in opt.photo_files if Path(p).exists()] if opt.photos else []
    photo_keys = [k for p, k in opt.photo_files if Path(p).exists()] if opt.photos else []
    if opt.photos and not photos:
        notes.append("Фото не добавлены: нет ни одной картинки.")
    if photos and words is None and audio and (any(photo_keys) or use_ai):
        words = _cached_words(base, workdir, opt, on_step)  # чтобы фото появлялись, когда о них говорят
    silent = [i for i, k in enumerate(photo_keys) if not k and photos[i].suffix.lower() not in VIDEO_EXT]
    if silent and words and use_ai:  # фото без подписи: ИИ смотрит, что на них, и находит место в речи
        on_step("🤖 ИИ ищет место для каждого фото...")
        sents = phrases(words, start, end)
        files = [photos[i] for i in silent]
        found = ai_cached(workdir, "place", json.dumps([[str(p) for p in files], sents], ensure_ascii=False),
                          lambda: ai.place_photos(files, sents), [""] * len(files))
        for i, word in zip(silent, found):
            photo_keys[i] = word
    # раскладка каждого фото: overlay — как выбрано в photo_style, background — за человеком, mix — по очереди
    if opt.photo_mode == "background":
        layouts = ["behind"] * len(photos)
    elif opt.photo_mode == "mix":
        layouts = [MIX_LAYOUTS[i % len(MIX_LAYOUTS)] for i in range(len(photos))]
    else:
        layouts = [opt.photo_style] * len(photos)
    if fit[1] < H * 0.9:  # видео занимает только полосу кадра: человек за фото был бы обрезан по её краю
        layouts = ["card" if x == "behind" else x for x in layouts]
    if photos:
        names = {"behind": "за человеком", "full": "на весь экран", "top": "сверху", "card": "карточкой"}
        notes.append(f"🖼 Фото: {len(photos)} шт. ({', '.join(dict.fromkeys(names.get(x, x) for x in layouts))})")

    # --- заголовок и финальный слайд (titles.py) ---
    look, accent, stills = frame_vf(opt, W, H, fit), titles.color(opt.sub_hl_color, "#FFD24A"), []
    hook_key, hook_photos, outro = "", [], None
    if (hook_text and not intro) or opt.cta:
        stills = title_frames(base, workdir, look, start, length)
    if hook_text and not intro:
        no_mask = fit[1] < H * 0.9 or not bgswap.MODEL.exists()  # видео полосой: текст за человеком окажется на размытом фоне
        hook_key, hook_photos = pick_title(titles.INTROS, opt.hook_style, hook_text, ("behind",) if no_mask else (), workdir, opt,
                                           use_ai, on_step, notes)
        opt.hook_style = hook_key
    if opt.cta:
        on_step("🏁 Рисую финальный слайд...")
        if cta_slide:
            outro = cta_slide
        else:
            key, found = pick_title(titles.OUTROS, opt.cta_style, cta_text, (), workdir, opt, use_ai, on_step, notes)
            opt.cta_style = key
            outro = title_clip(titles.outro, "outro", ".mp4", key, dict(W=W, H=H, text=cta_text, accent=accent,
                                                                        bg=titles.color(opt.cta_bg, "#111111")),
                               found, stills, opt.logo_file, workdir)
            notes.append(f"🏁 Финальный слайд: {titles.OUTROS[key][0].lower()}")
    total = length + (titles.OUTRO_SEC if opt.cta else 0)
    hook_end = min(INTRO_SEC, length) if hook_text else 0

    if use_ai and opt.music and opt.music_track == "ai":
        ai_music(base, workdir, opt, phrases(words, start, end), on_step)
    ai_sound, accents = None, []
    if use_ai and words and opt.sfx and opt.sfx_track == "ai":
        ai_sound, accents = ai_whooshes(workdir, phrases(words, start, end), start, on_step)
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
    # -ss/-t перед -i: ffmpeg берёт только нужный кусок, и время в нём начинается с 0 (как в субтитрах)
    cut = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    inputs = [*cut, "-i", str(base.resolve())]
    n_inputs, vid, aud = 1, 0, 0

    def add_image(path: Path, dur: float = length) -> int:
        nonlocal n_inputs, inputs
        loop = ["-stream_loop", "-1"] if path.suffix.lower() in VIDEO_EXT else ["-loop", "1"]
        inputs += [*loop, "-t", f"{dur:.3f}", "-i", str(path.resolve())]
        n_inputs += 1
        return n_inputs - 1

    overlays, media = [], []  # (готовая картинка, начало, конец, раскладка) и (видео/перебивка, раскладка, начало, конец)
    show = {"background": 4.0, "mix": 3.0}.get(opt.photo_mode, 2.5)
    for p, layout, (a, b) in zip(photos, layouts, overlay_slots(photo_keys, length, start, words, show, hook_end)):
        if p.suffix.lower() in VIDEO_EXT:  # видео клиента — перебивкой в той же раскладке, что и фото
            media.append((p, layout, a, b))
        else:
            overlays.append((card_for(p, workdir, W, H, layout, "", b - a), a, b, layout))
    if opt.term_images:
        overlays = term_overlays(words or [], workdir, opt, W, H, start, length, overlays, on_step, notes, use_ai, cards)
    if hook_end:  # заголовок и картинка одновременно спорят за внимание: картинка ждёт его конца
        overlays = [(card, max(a, hook_end), b, lay) for card, a, b, lay in overlays if b - max(a, hook_end) >= 0.8]
        plan_media = [(p, lay, max(a, hook_end), b) for p, lay, a, b in plan_media if b - max(a, hook_end) >= 0.8]
    pictured, cards = [c for c in cards if c[4]], [c for c in cards if not c[4]]
    if pictured:
        overlays = name_overlays(pictured, workdir, opt, W, H, hook_end, overlays, media, on_step, notes)
    busy = [(a, b) for _, a, b, _ in overlays] + [(m[2], m[3]) for m in media]
    media += [m for m in plan_media if not any(a < m[3] and m[2] < b for a, b in busy)]  # перебивки ИИ — без наложений
    frozen = [m for m in media if m[0].suffix.lower() not in VIDEO_EXT]  # фото вместо видео: оживляем наездом
    media = [m for m in media if m not in frozen]
    overlays += [(card_for(p, workdir, W, H, lay, "", b - a), a, b, lay) for p, lay, a, b in frozen]

    # карточки с датами — не под заголовком и не поверх другой картинки: два акцента сразу спорят за внимание
    taken = [(a, b) for _, a, b, lay in overlays ] + [(m[2], m[3]) for m in media]
    facts = []
    for a, b, text, note, _ in cards:
        a = max(a, hook_end)  # дата прозвучала под заголовком — покажем сразу после него
        # между карточками пауза от 2 с: подряд они висят весь ролик и закрывают кадр (в примерах — редкие акценты)
        if b - a >= 0.8 and not any(a < y and x < b for x, y in taken) and (not facts or a >= facts[-1][1] + 2.0):
            text = strip_emoji(text)
            facts.append((a, b, text, strip_emoji(note), slides.count_frames(text)))  # число набегает, как в роликах монтажёров
            taken.append((a, b))
    if opt.facts and facts:
        notes.append(f"🗓 Даты и названия: {len(facts)}")
    use_ass, shades = bool(lines or facts), []
    if use_ass:
        if not has_subtitles_filter():
            raise RuntimeError("В ffmpeg нет фильтра subtitles (нужен libass). На macOS: brew install ffmpeg-full")
        low = {"top": 0.46, "card": motion.CARD_LOW}  # докуда сверху кадр занят картинкой
        blocked = [(a, b, int(H * low[lay])) for a, b, lay in [*((a, b, lay) for _, a, b, lay in overlays),
                                                              *((a, b, lay) for _, lay, a, b in media)] if lay in low]
        if hook_key == "photo_split":
            blocked.append((0.0, hook_end, int(H * titles.TOP_SHARE)))
        bottoms = subs.write_ass(workdir / "subs.ass", lines, opt, W, H, keywords, facts,
                                 skip_until=0 if opt.sub_pos == "bottom" and not (opt.sub_size == "XL" and hook_key in titles.LOW) else hook_end,
                                 blocked=blocked)
        shades = [slides.fact_shade(workdir / f"fact_{i}.png", W, y) for i, y in enumerate(bottoms)]

    # человек поверх фото «за человеком» и карточек: фото не закрывают лицо
    matte = [(a, b) for _, a, b, lay in overlays if lay in ("behind", "card")] + \
            [(m[2], m[3]) for m in media if m[1] == "behind"] + ([(0.0, hook_end)] if hook_key == "behind" else [])
    zooms = punch_spans(phrases(words, start, end), start, length, matte, hook_end) if opt.punch and words else []
    if zooms:
        notes.append(f"🔍 Смена крупности: {len(zooms)}")
    mask_idx = None
    if matte:
        small = tuple(int(x * min(1, 1280 / max(fit))) // 2 * 2 for x in fit)  # маску в 1080p не считаем: вдвое дольше, а край тот же
        key = hashlib.md5(json.dumps([str(base), small, start, length, matte]).encode()).hexdigest()[:8]
        mask = workdir / f"mask_{key}.mkv"
        if not mask.exists():
            on_step("🧍 Вырезаю человека из кадра...")
            part = mask.with_suffix(".part.mkv")  # недописанная маска не должна сойти за готовую при повторе
            bgswap.person_mask(base, part, small, start, length, matte, on_step)
            part.rename(mask)
        inputs += ["-i", str(mask.resolve())]  # уже вырезан нужный кусок
        mask_idx, n_inputs = n_inputs, n_inputs + 1

    if hook_key:
        on_step("🪝 Рисую заголовок...")
        scene = dict(W=W, H=H, text=hook_text, accent=accent)
        if hook_key == "behind":
            head = bgswap.head_top(mask, hook_end / 2)
            if head is None:  # человека в начале нет — прятать текст не за кого
                hook_key = "big_type"
            else:
                scene["head"] = ((H - fit[1]) / 2 + head * fit[1]) / H
        intro = title_clip(titles.intro, "intro", ".mkv", hook_key, scene, hook_photos, stills, opt.logo_file, workdir)
        notes[:] = [f"{n} ({titles.INTROS[hook_key][0].lower()})" if n.startswith("🪝") else n for n in notes]

    # картинка приходит в ffmpeg только на время своего показа (быстрее, чем крутить её весь ролик)
    overlay_inputs = [(add_image(card, b - a + 0.1), a, b, lay) for card, a, b, lay in overlays]
    media_inputs = [add_image(m[0]) for m in media]
    fact_inputs = [add_image(path, f[1] - f[0] + 0.1) for path, f in zip(shades, facts)]
    intro_input = add_image(intro, INTRO_SEC + (0 if hook_key else 0.1)) if intro else None
    outro_input = add_image(outro, titles.OUTRO_SEC) if outro else None
    music_idx = None
    if music:
        inputs += ["-stream_loop", "-1", "-i", str(music.resolve())]
        music_idx = n_inputs
        n_inputs += 1
    # звуковые эффекты: вжух на появление фото и перебивок, щелчок на заголовок и карточки
    whoosh = pick_sfx(opt, ai_sound) if opt.sfx else None
    pop = next(iter(sfx_tracks("pop")), None) if opt.sfx else None
    sfx = []  # (номер входа, громкость, [время, ...])
    if opt.sfx and not whoosh:
        notes.append("Звуковые эффекты не добавлены: нет файлов в sfx/ (python tools/get_sfx.py)")
    vol = SFX_VOLUME.get(opt.sfx_volume, 0.45)
    shown = []
    for t in sorted([o[1] for o in overlays] + [m[2] for m in media]) + accents:  # один и тот же вжух на каждой вставке выдаёт автомонтаж
        if all(abs(t - x) >= WHOOSH_GAP for x in shown):
            shown.append(t)
    for path, times, k in ((whoosh, sorted(shown), 1),
                           (pop, ([0.0] if hook_text else []) + [f[0] for f in facts] + ([length] if opt.cta else []), 0.6)):
        if path and times:
            peak = sfx_peak(path)  # звук бьёт сильнее всего в момент появления, а не раньше
            inputs += ["-i", str(path.resolve())]
            sfx.append((n_inputs, vol * k, [max(t - peak, 0) for t in times]))
            n_inputs += 1
    if sfx:
        notes.append(f"🔊 Звуковые эффекты: {sum(len(s[2]) for s in sfx)}")

    # --- видео ---
    vf = f"[{vid}:v]fps={bgswap.FPS},{look}"
    if zooms:
        vf += punch_vf(zooms, W, H)
    last = None
    if overlay_inputs or media_inputs or fact_inputs or intro_input is not None or mask_idx is not None:
        vf += "[base]"
        last = "base"
    if mask_idx is not None:  # копия кадра, где видно только человека
        vf += (f";[base]split[base1][pc];[{mask_idx}:v]format=gray,scale={fit[0]}:{fit[1]},"
               f"pad={W}:{H}:{(W - fit[0]) // 2}:{(H - fit[1]) // 2}:black[mk];[pc][mk]alphamerge[person]")
        last = "base1"
    top_h = int(H * 0.46) // 2 * 2  # высота перебивки сверху, как у карточки «top» (motion.clip)

    def speaker_down(last: str, tag: str, on: str) -> tuple[str, str]:
        """Пока перебивка сверху, человек съезжает вниз: показываем полосу кадра с 12% высоты, где обычно голова.
        shortcut: полоса фиксированная; если лицо у самого края кадра — искать голову по маске (bgswap)."""
        return (f";[{last}]split[sa{tag}][sb{tag}];[sb{tag}]crop={W}:{H - top_h}:0:{int(H * 0.12)}[sc{tag}];"
                f"[sa{tag}][sc{tag}]overlay=0:{top_h}:{on}[sd{tag}]"), f"sd{tag}"

    for j, (idx, a, b, layout) in enumerate(overlay_inputs):
        T, on = f"(t-{a:.2f})", f"enable='between(t,{a:.2f},{b:.2f})'"
        rise = f"pow(1-min({T}/0.35,1),3)"  # 1 → 0: быстро, потом мягко тормозит
        soft = 0.4 if layout == "behind" else 0.25
        # фото за человеком просто проступает: резкое появление выдаёт, что фон подменили
        # на весь экран и пополам — прямая склейка, как режет человек: полупрозрачная картинка поверх лица выглядит призраком
        fades = "null" if layout in ("full", "top") else ("" if layout == "behind" else blur_edges(a, b) + ",") + \
            f"fade=t=in:st={a:.2f}:d={soft}:alpha=1,fade=t=out:st={max(b - soft, a):.2f}:d={soft}:alpha=1"
        pos = "0:0"
        if layout == "top":  # верхняя половина: выезжает сверху, человек съезжает вниз
            pos = f"0:'-h*{rise}'"
            down, last = speaker_down(last, f"c{j}", on)
            vf += down
        elif layout == "card":  # карточка поднимается на место
            pos = f"(W-w)/2:'if(gt(h,H*0.25),H*0.08,H*0.14)+H*0.03*{rise}'"  # невысокая — ниже шапки Instagram
        vf += (f";[{idx}:v]setpts=PTS-STARTPTS+{a:.2f}/TB,format=rgba,{fades}[p{j}];"
               f"[{last}][p{j}]overlay={pos}:{on}[o{j}]")
        last = f"o{j}"
    for j, (idx, (p, layout, a, b)) in enumerate(zip(media_inputs, media)):
        tag = f"m{j}"
        # видео-перебивка начинает играть с начала своего слота, а не с начала ролика
        src = f"[{idx}:v]setpts=PTS-STARTPTS+{a:.2f}/TB," if p.suffix.lower() in VIDEO_EXT else f"[{idx}:v]"
        on = f"enable='between(t,{a:.2f},{b:.2f})'"
        if layout in ("full", "behind"):
            # на весь экран — прямая склейка, за человеком — проступает
            blur = ("" if layout == "full" else
                    f",format=rgba,fade=t=in:st={a:.2f}:d=0.4:alpha=1,fade=t=out:st={max(b - 0.4, a):.2f}:d=0.4:alpha=1")
            vf += f";{src}{broll_fit(p, W, H, tag)}{blur}[p{tag}];[{last}][p{tag}]overlay=0:0:{on}[o{tag}]"
        elif layout == "top":
            down, last = speaker_down(last, tag, on)
            vf += down + f";{src}{broll_fit(p, W, top_h, tag)}[p{tag}];[{last}][p{tag}]overlay=0:0:{on}[o{tag}]"
        else:  # карточкой: небольшое окно сверху по центру
            pw, ph = int(W * 0.72) // 2 * 2, int(H * 0.35) // 2 * 2
            vf += (f";{src}scale={pw}:{ph}:force_original_aspect_ratio=decrease,pad=iw+12:ih+12:6:6:white,format=rgba,"
                   f"{blur_edges(a, b)},"
                   f"fade=t=in:st={a:.2f}:d=0.25:alpha=1,fade=t=out:st={max(b - 0.2, a):.2f}:d=0.2:alpha=1[p{tag}];"
                   f"[{last}][p{tag}]overlay=(W-w)/2:'H*0.05-max(0,1-(t-{a:.2f})/0.25)*50':{on}[o{tag}]")
        last = f"o{tag}"

    def with_intro(last: str) -> tuple[str, str]:
        """Заголовок: titles рисует его с прозрачностью и уводит с кадра сам, слайд по примеру клиента растворяем тут."""
        fade = "" if hook_key else f",fade=t=out:st={INTRO_SEC - 0.25:.2f}:d=0.25:alpha=1"
        return (f";[{intro_input}:v]scale={W}:{H},setsar=1,format=yuva420p{fade}[intro];"
                f"[{last}][intro]overlay=0:0:eof_action=pass:enable='lt(t,{INTRO_SEC})'[oi]"), "oi"

    if hook_key == "behind":
        graph, last = with_intro(last)
        vf += graph
    if mask_idx is not None:
        on = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in matte)
        vf += f";[{last}][person]overlay=0:0:enable='{on}'[pm]"
        last = "pm"
    if hook_key == "photo_split":
        graph, last = speaker_down(last, "hook", f"enable='lt(t,{INTRO_SEC - 0.2})'")
        vf += graph
    cover = intro_input is not None and (not hook_key or hook_key in titles.FULL_SCREEN)  # закрывает и субтитры
    if intro_input is not None and not cover and hook_key != "behind":
        graph, last = with_intro(last)
        vf += graph
    for j, (idx, (a, b, *_)) in enumerate(zip(fact_inputs, facts)):  # поверх человека: текст должен читаться целиком
        vf += (f";[{idx}:v]setpts=PTS-STARTPTS+{a:.2f}/TB,format=rgba,fade=t=in:st={a:.2f}:d=0.25:alpha=1,"
               f"fade=t=out:st={max(b - 0.25, a):.2f}:d=0.25:alpha=1[f{j}];"
               f"[{last}][f{j}]overlay=0:0:enable='between(t,{a:.2f},{b:.2f})'[of{j}]")
        last = f"of{j}"
    if last:
        vf += f";[{last}]null"
    if use_ass:
        fonts_dir = os.path.relpath(FONTS_DIR, os.path.realpath(workdir)).replace("\\", "/")  # относительный путь: без проблем с C: на Windows
        vf += f",subtitles=subs.ass:fontsdir={fonts_dir}"
    if cover:
        graph, last = with_intro("under")
        vf += f"[under]{graph};[{last}]null"
    vf += ",setsar=1,format=yuv420p"
    if outro_input is not None:  # в том же проходе: второе сжатие портило картинку и занимало столько же времени
        still = "" if outro.suffix.lower() in VIDEO_EXT else "fade=t=in:st=0:d=0.25,"
        vf += (f",trim=duration={length:.3f},setpts=PTS-STARTPTS[vm];[{outro_input}:v]fps={bgswap.FPS},scale={W}:{H},{still}"
               f"setsar=1,format=yuv420p,setpts=PTS-STARTPTS[vo];[vm][vo]concat=n=2:v=1:a=0")
    if opt.fades:
        vf += f"{',' if outro_input is None else '[va];[va]'}fade=t=in:st=0:d=0.5,fade=t=out:st={max(total - 0.5, 0):.2f}:d=0.5"
    vf += "[v]"

    # --- звук ---
    af, a_out = "", "amain" if sfx else "aout"
    music_fx = f"afade=t=in:st=0:d=0.5,afade=t=out:st={max(total - 1.5, 0):.2f}:d=1.5"  # музыка идёт и под финальным слайдом
    if audio:
        af = f"[{aud}:a]anull"
        if opt.audio_clean:
            af += ",highpass=f=80,afftdn=nf=-25,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100"
            notes.append("🎙 Звук очищен и выровнен")
        if opt.fades:
            af += f",afade=t=in:st=0:d=0.5,afade=t=out:st={max(length - 0.5, 0):.2f}:d=0.5"
        if opt.cta:
            af += ",apad"  # после речи — тишина до конца финального слайда
        if music:
            vol = MUSIC_VOLUME.get(opt.music_volume, 0.15) * 1.8  # громче, но приглушается, когда говорят
            af += (f",asplit[voice][side];[{music_idx}:a]volume={vol},{music_fx}[m];"
                   f"[m][side]sidechaincompress=threshold=0.03:ratio=6:attack=30:release=400[mduck];"
                   f"[voice][mduck]amix=inputs=2:duration=first:normalize=0")
        af += f"[{a_out}]"
    elif music:
        vol = MUSIC_VOLUME.get(opt.music_volume, 0.15) * 4
        af = f"[{music_idx}:a]volume={vol},{music_fx}[{a_out}]"
    else:
        af = f"anullsrc=r=44100:cl=stereo,atrim=0:{total:.3f}[{a_out}]"
    if sfx:  # каждый эффект — копия звука со своей задержкой, всё смешивается с основной дорожкой
        labels = []
        for i, (idx, v, times) in enumerate(sfx):
            af += f";[{idx}:a]volume={v:.2f},asplit={len(times)}" + "".join(f"[x{i}_{n}]" for n in range(len(times)))
            for n, t in enumerate(times):
                af += f";[x{i}_{n}]adelay={int(t * 1000)}:all=1[y{i}_{n}]"
                labels.append(f"[y{i}_{n}]")
        af += f";[amain]{''.join(labels)}amix=inputs={len(labels) + 1}:duration=first:normalize=0[aout]"

    # звук — отдельным проходом: в общем графе его цепочка (loudnorm смотрит на секунды вперёд) заставляла ffmpeg
    # копить несжатые кадры видео, рендер съедал больше 1 ГБ
    mix = workdir / "mix.wav"
    run([FFMPEG, "-y", *inputs, "-filter_complex", af, "-map", "[aout]", "-t", f"{total:.3f}",
         "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", mix.name], cwd=workdir)
    out = workdir / "result.mp4"
    cmd = [FFMPEG, "-y", *inputs, "-i", mix.name, "-filter_complex", vf, "-map", "[v]", "-map", f"{inputs.count('-i')}:a",
           "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
           "-t", f"{total:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-maxrate", f"{rate}k", "-bufsize", f"{rate * 2}k", "-r", "30",
           "-movflags", "+faststart", out.name]
    log.info("ffmpeg: %s", " ".join(cmd))
    run(cmd, cwd=workdir)  # cwd нужен, чтобы фильтр subtitles нашёл subs.ass (на Windows иначе проблемы с путями)

    log.info("Готово: %s, отчёт: %s", out, notes)
    return out, notes


if __name__ == "__main__":  # распознавание речи отдельным процессом, запускает _cached_words
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _src, _language, _hotwords, _out, _engine = sys.argv[1:]
    _words = transcribe_gigaam(Path(_src), _language) if _engine == "gigaam" else transcribe(Path(_src), _language, _hotwords)
    Path(_out).write_text(json.dumps(_words, ensure_ascii=False), encoding="utf-8")
