"""Маска человека в кадре: MediaPipe Selfie Segmentation (бесплатно, локально, быстро).
По маске человек рисуется поверх фото — фото «за человеком» и карточки не закрывают лицо."""

import logging
import subprocess
from pathlib import Path

import numpy as np

from config import FFMPEG, CPU_THREADS, FFPROBE, MODELS_DIR

log = logging.getLogger("motionbot.bgswap")
MODEL = MODELS_DIR / "selfie_segmenter.tflite"
MASK_SIDE = 512  # длинная сторона маски в пикселях


def _fps(path: Path) -> str:
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    rate = out.stdout.strip() or "30/1"
    return rate if rate != "0/0" else "30/1"


def person_mask(src: Path, dst: Path, fit: tuple[int, int], start: float = 0, length: float = 0, on_progress=None,
                only: list[tuple[float, float]] | None = None):
    """Видео-маска: белое — человек, чёрное — всё остальное. Только кусок [start, start+length].
    Считается в малом размере (модель всё равно видит 256x256), до fit её растягивает ffmpeg в editor:
    в полном размере кадра вырезка шла минутами и упиралась в лимит памяти (контейнер убивало).
    only — отрезки [(a, b)] от start, где маска нужна; в остальное время кадр чёрный, нейросеть не работает."""
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    k = min(1.0, MASK_SIDE / max(fit))
    fw, fh = max(int(fit[0] * k) // 2 * 2, 2), max(int(fit[1] * k) // 2 * 2, 2)
    fps_str = _fps(src)
    num, den = (int(x) for x in fps_str.split("/"))
    fps = num / den if den else 30.0
    if fps > 30:  # итоговый ролик 30 кадров/с: считать 50-60 кадров в секунду незачем
        fps_str, fps = "30", 30.0

    segmenter = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL)),
        running_mode=vision.RunningMode.VIDEO,
        output_confidence_masks=True,
    ))

    window = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"] if length else []
    reader = subprocess.Popen([FFMPEG, "-loglevel", "error", "-threads", CPU_THREADS, *window, "-i", str(src), "-vf", f"fps={fps_str},scale={fw}:{fh}",
                               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    writer = subprocess.Popen([FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray",
                               "-s", f"{fw}x{fh}", "-r", fps_str, "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                               "-threads", CPU_THREADS, "-crf", "18", "-pix_fmt", "yuv420p", str(dst)], stdin=subprocess.PIPE)
    frame_bytes = fw * fh * 3
    i = 0
    prev_mask = None
    try:
        while True:
            buf = reader.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            t = i / fps
            if only and not any(a - 0.3 <= t <= b + 0.3 for a, b in only):
                writer.stdin.write(bytes(fw * fh))  # человек тут не нужен — чёрный кадр
                prev_mask = None
                i += 1
                continue
            frame = np.frombuffer(buf, np.uint8).reshape(fh, fw, 3)
            result = segmenter.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=frame),
                                                 int(t * 1000))
            mask = result.confidence_masks[0].numpy_view().reshape(fh, fw)
            mask = np.clip((mask - 0.35) / 0.3, 0, 1)  # чётче край
            if prev_mask is not None:
                mask = 0.6 * mask + 0.4 * prev_mask  # меньше мерцания между кадрами
            prev_mask = mask
            writer.stdin.write((mask * 255).astype(np.uint8).tobytes())
            i += 1
            if on_progress and i % 150 == 0:
                on_progress(f"🧍 Вырезаю человека из кадра... {t:.0f} сек")
    finally:
        reader.stdout.close()
        reader.wait()
        writer.stdin.close()
        writer.wait()
        segmenter.close()
    if writer.returncode != 0 or i == 0:
        raise RuntimeError("Не получилось вырезать человека из кадра")
    log.info("Маска человека: %d кадров", i)
