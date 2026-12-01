import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}

# Адрес локального Bot API сервера (например http://localhost:8081).
# Пусто = обычный api.telegram.org с лимитом 20 МБ на скачивание.
LOCAL_API_URL = os.getenv("LOCAL_API_URL", "").strip()

# tiny / base / small / medium / large-v3. Для казахского лучше medium.
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small")
WORKERS = int(os.getenv("WORKERS", "1"))
FFMPEG = os.getenv("FFMPEG", "ffmpeg")
FFPROBE = os.getenv("FFPROBE", "ffprobe")

WORK_DIR = BASE_DIR / "work"
MUSIC_DIR = BASE_DIR / "music"
DB_PATH = BASE_DIR / "motionbot.db"

# Лимиты Telegram Bot API
if LOCAL_API_URL:
    MAX_DOWNLOAD_MB = 2000
    MAX_UPLOAD_MB = 2000
else:
    MAX_DOWNLOAD_MB = 20
    MAX_UPLOAD_MB = 50
