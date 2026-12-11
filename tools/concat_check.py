"""Самопроверка склейки: вертикальное видео со звуком + горизонтальное без звука = одно видео в кадре первого.
Запуск: venv/bin/python tools/concat_check.py"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import editor  # noqa: E402

tmp = Path(tempfile.mkdtemp())
a, b, out = tmp / "a.mp4", tmp / "b.mp4", tmp / "out.mp4"
editor.run([editor.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=720x1280:rate=25:duration=2",
            "-f", "lavfi", "-i", "sine=duration=2", "-shortest", str(a)])
editor.run([editor.FFMPEG, "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=60:duration=3", str(b)])

editor.concat([a, b], out)

st = json.loads(editor.run([editor.FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,width,height",
                            "-of", "json", str(out)]).stdout)["streams"]
video = next(s for s in st if s["codec_type"] == "video")
assert (video["width"], video["height"]) == (720, 1280), video
assert any(s["codec_type"] == "audio" for s in st), st
assert abs(editor.get_duration(out) - 5) < 0.2, editor.get_duration(out)
print("concat ok")
