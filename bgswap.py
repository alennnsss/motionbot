"""Маска человека в кадре: Robust Video Matting (бесплатно, локально). Модель помнит прошлые кадры, поэтому край
не мерцает, и видит волосы и пальцы, а не грубый силуэт. По маске человек рисуется поверх фото."""

import logging
import subprocess
from pathlib import Path

import numpy as np

from config import CPU_THREADS, FFMPEG, MODELS_DIR

log = logging.getLogger("motionbot.bgswap")
MODEL = MODELS_DIR / "rvm_mobilenetv3_fp32.onnx"
FPS = 30  # столько же кадров берёт из исходника editor: маска и видео обязаны совпадать кадр в кадр
WARMUP = 0.3  # за сколько секунд до фото включать модель: на первых кадрах край ещё грубый
DESK = (0.52, 0.72)  # доли высоты: между ними фото растворяется, ниже остаётся сам ролик (стол, руки, ноги)


def person_mask(src: Path, dst: Path, fit: tuple[int, int], start: float, length: float, only: list[tuple[float, float]],
                on_progress=None):
    """Видео-маска куска [start, start+length]: белое — показываем ролик, чёрное — фото.
    Низ кадра всегда белый: иначе человек за столом висит в воздухе.
    only — отрезки [(a, b)] от start, где маска нужна; в остальное время кадр чёрный, нейросеть не работает."""
    import onnxruntime as ort

    fw, fh = fit
    options = ort.SessionOptions()
    options.intra_op_num_threads = int(CPU_THREADS)
    net = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
    ratio = np.array([min(1.0, 480 / max(fit))], np.float32)  # человека ищет в малом размере, край уточняет в полном
    ramp = np.clip((np.arange(fh, dtype=np.float32)[:, None] / fh - DESK[0]) / (DESK[1] - DESK[0]), 0, 1)
    floor = ramp * ramp * (3 - 2 * ramp)

    reader = subprocess.Popen([FFMPEG, "-loglevel", "error", "-threads", CPU_THREADS, "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
                               "-i", str(src), "-vf", f"fps={FPS},scale={fw}:{fh}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                              stdout=subprocess.PIPE)
    # без потерь: сжатие h264 добавляло на край маски свои квадратики
    writer = subprocess.Popen([FFMPEG, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "gray", "-s", f"{fw}x{fh}",
                               "-r", str(FPS), "-i", "-", "-c:v", "ffv1", "-threads", CPU_THREADS, "-pix_fmt", "gray", str(dst)],
                              stdin=subprocess.PIPE)
    fresh = [np.zeros((1, 1, 1, 1), np.float32)] * 4
    memory, i, frame_bytes = fresh, 0, fw * fh * 3
    try:
        while len(buf := reader.stdout.read(frame_bytes)) == frame_bytes:
            t = i / FPS
            i += 1
            if not any(a - WARMUP <= t <= b + 0.1 for a, b in only):
                writer.stdin.write(bytes(fw * fh))
                memory = fresh
                continue
            frame = np.frombuffer(buf, np.uint8).reshape(fh, fw, 3).transpose(2, 0, 1)[None].astype(np.float32) / 255
            _, alpha, *memory = net.run(None, {"src": frame, "downsample_ratio": ratio,
                                               **{f"r{k}i": m for k, m in enumerate(memory, 1)}})
            writer.stdin.write((np.maximum(alpha[0, 0], floor) * 255).astype(np.uint8).tobytes())
            if on_progress and i % 150 == 0:
                on_progress(f"🧍 Вырезаю человека из кадра... {t:.0f} сек")
    finally:
        reader.stdout.close()
        reader.wait()
        writer.stdin.close()
        writer.wait()
    if writer.returncode != 0 or i == 0:
        raise RuntimeError("Не получилось вырезать человека из кадра")
    log.info("Маска человека: %d кадров", i)


def person_columns(src: Path, times: list[float], width: int = 320) -> np.ndarray | None:
    """Где по горизонтали человек: доля «человека» в каждом столбце кадра шириной width, сумма по кадрам times.
    Каждый кадр — отдельно, без памяти модели: край грубее, но для поиска центра хватает. None — человека не нашли."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = int(CPU_THREADS)
    net = ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])
    total, area = None, 0
    for t in times:
        out = subprocess.run([FFMPEG, "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1",
                              "-vf", f"scale={width}:-2", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True)
        if out.returncode != 0 or not out.stdout or len(out.stdout) % (width * 3):
            continue
        h = len(out.stdout) // (width * 3)
        frame = np.frombuffer(out.stdout, np.uint8).reshape(h, width, 3).transpose(2, 0, 1)[None].astype(np.float32) / 255
        _, alpha, *_ = net.run(None, {"src": frame, "downsample_ratio": np.array([1.0], np.float32),
                                      **{f"r{k}i": np.zeros((1, 1, 1, 1), np.float32) for k in range(1, 5)}})
        cols = alpha[0, 0].sum(axis=0)
        area += h * width
        total = cols if total is None else total + cols
    if total is None or total.sum() < 0.02 * area:  # меньше пары процентов кадра — человека нет
        return None
    return total / total.sum()


def head_top(mask: Path, t: float) -> float | None:
    """Где на маске начинается голова: доля высоты сверху. None — человека нет (низ маски белый всегда, его не считаем)."""
    out = subprocess.run([FFMPEG, "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(mask), "-frames:v", "1", "-vf", "scale=90:160",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
    if len(out) != 90 * 160:
        return None
    rows = (np.frombuffer(out, np.uint8).reshape(160, 90) > 128).mean(axis=1) > 0.05
    top = int(rows.argmax()) / 160
    return top if rows.any() and top < DESK[0] else None
