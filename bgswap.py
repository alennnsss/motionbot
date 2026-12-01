"""Замена фона за человеком на фото. Человека вырезает MediaPipe Selfie Segmentation (бесплатно, локально, быстро)."""

import logging
import subprocess
from pathlib import Path

import numpy as np

from config import FFMPEG, FFPROBE, MODELS_DIR

log = logging.getLogger("motionbot.bgswap")
MODEL = MODELS_DIR / "selfie_segmenter.tflite"


def _fps(path: Path) -> str:
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=avg_frame_rate", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    rate = out.stdout.strip() or "30/1"
    return rate if rate != "0/0" else "30/1"


def _load_cover(path: Path, w: int, h: int) -> np.ndarray:
    """Фото, растянутое на весь кадр с обрезкой краёв."""
    out = subprocess.run([FFMPEG, "-loglevel", "error", "-i", str(path), "-vf",
                          f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True)
    return np.frombuffer(out.stdout, np.uint8).reshape(h, w, 3).astype(np.float32)


def replace_background(src: Path, dst: Path, size: tuple[int, int], fit: tuple[int, int],
                       photos: list[Path], slots: list[tuple[float, float]], start: float = 0, length: float = 0,
                       on_progress=None):
    """Кадр видео (размер fit) кладётся по центру кадра size, а всё, что не человек, заменяется фото.
    Обрабатывается только кусок [start, start+length]. slots — для каждого фото (начало, конец) от начала куска."""
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    W, H = size
    fw, fh = fit
    x0, y0 = (W - fw) // 2, (H - fh) // 2
    backgrounds = [_load_cover(p, W, H) for p in photos]
    fps_str = _fps(src)
    num, den = (int(x) for x in fps_str.split("/"))
    fps = num / den if den else 30.0

    segmenter = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
        base_options=BaseOptions(model_asset_path=str(MODEL)),
        running_mode=vision.RunningMode.VIDEO,
        output_confidence_masks=True,
    ))

    window = ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"] if length else []
    reader = subprocess.Popen([FFMPEG, "-loglevel", "error", *window, "-i", str(src), "-vf", f"scale={fw}:{fh}",
                               "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    writer = subprocess.Popen([FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                               "-s", f"{W}x{H}", "-r", fps_str, "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                               "-crf", "18", "-pix_fmt", "yuv420p", str(dst)], stdin=subprocess.PIPE)
    frame_bytes = fw * fh * 3
    i = 0
    prev_mask = None
    try:
        while True:
            buf = reader.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(fh, fw, 3)
            t = i / fps
            result = segmenter.segment_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=frame),
                                                 int(t * 1000))
            mask = result.confidence_masks[0].numpy_view().reshape(fh, fw)
            mask = np.clip((mask - 0.35) / 0.3, 0, 1)  # чётче край
            if prev_mask is not None:
                mask = 0.6 * mask + 0.4 * prev_mask  # меньше мерцания между кадрами
            prev_mask = mask
            m = mask[..., None]

            k = next((j for j, (a, b) in enumerate(slots) if a <= t < b), len(slots) - 1)
            out = backgrounds[k].copy()
            region = out[y0:y0 + fh, x0:x0 + fw]
            out[y0:y0 + fh, x0:x0 + fw] = frame * m + region * (1 - m)
            writer.stdin.write(out.astype(np.uint8).tobytes())
            i += 1
            if on_progress and i % 150 == 0:
                on_progress(f"🖼 Меняю фон... {t:.0f} сек")
    finally:
        reader.stdout.close()
        reader.wait()
        writer.stdin.close()
        writer.wait()
        segmenter.close()
    if writer.returncode != 0 or i == 0:
        raise RuntimeError("Не получилось заменить фон")
    log.info("Фон заменён: %d кадров", i)
