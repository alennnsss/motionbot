"""Полный монтаж реального ролика без Telegram и без ИИ: паузы, Whisper, субтитры, фото за человеком (маска),
карточки, музыка, звуки. Печатает время и пик памяти — на сервере лимит 8 ГБ.
Запуск: venv/bin/python tools/e2e_check.py путь/к/видео.mp4"""

import resource
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402
from config import FFMPEG  # noqa: E402

src = Path(sys.argv[1])
editor.ai.available = lambda: False  # без сети и без трат на ИИ
with tempfile.TemporaryDirectory() as tmp:
    T = Path(tmp)
    photos = []
    for i, c in enumerate(("red", "blue", "green", "yellow")):
        photos.append(T / f"p{i}.jpg")
        editor.run([FFMPEG, "-y", "-f", "lavfi", "-i", f"color=c={c}:s=1080x1350", "-frames:v", "1", str(photos[-1])])
    o = editor.EditOptions(photos=True, photo_mode="mix", photo_files=[[str(p), ""] for p in photos],
                           ai_plan=False, term_images=False, language="ru",  # как в задачах на сервере:
                           cut_silence=True, subtitles=True, sub_anim="karaoke", sub_keywords=True,
                           sub_emotions=True, music=True, sfx=True, audio_clean=True, cta=True)
    steps = []
    t0 = time.time()
    out, notes = editor.process(src, T, o, lambda s: steps.append((round(time.time() - t0, 1), s)))
    took = time.time() - t0
    dur, src_dur = editor.get_duration(out), editor.get_duration(src)
    assert dur > 0.5 * src_dur, (dur, src_dur)
    assert list(T.glob("mask_*.mp4")), "маска человека не построилась"
    assert (T / "subs.ass").exists(), "нет субтитров"
    vol = editor.run([FFMPEG, "-i", str(out), "-af", "volumedetect", "-vn", "-f", "null", "-"]).stderr
    mean = float(vol.split("mean_volume:")[1].split("dB")[0])
    assert mean > -35, f"звук слишком тихий или пропал: {mean} dB"
    mb = lambda ru: ru.ru_maxrss / (1 << 20 if sys.platform == "darwin" else 1 << 10)
    print(f"ok: {took:.0f} сек на {src_dur:.0f}-сек ролик, итог {dur:.1f} сек")
    print(f"пик памяти: бот {mb(resource.getrusage(resource.RUSAGE_SELF)):.0f} МБ, "
          f"самый тяжёлый Whisper/ffmpeg {mb(resource.getrusage(resource.RUSAGE_CHILDREN)):.0f} МБ")
    for s in steps:
        print("  ", *s)
    print("заметки:", notes)
