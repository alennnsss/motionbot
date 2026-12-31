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

# small / medium / large-v3-turbo / large-v3. Чем больше, тем точнее (особенно казахский), но медленнее.
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "large-v3-turbo")
# whisper / gigaam. GigaAM (Сбер): на русском и казахском ошибается в 2–4 раза реже и в 4 раза быстрее,
# но берёт ~5 ГБ памяти против ~2,3 ГБ у Whisper. Если GigaAM упадёт, ролик распознаёт Whisper.
ASR_ENGINE = os.getenv("ASR_ENGINE", "whisper")
GIGAAM_MODEL = "ai-sage/GigaAM-Multilingual-v2"
GIGAAM_REVISION = "c21483b5e185ff32f6fb2e2c801f92f4e7fbfee8"  # закреплено: код модели запускается из её репозитория
WORKERS = int(os.getenv("WORKERS", "1"))
# потоки ffmpeg и Whisper: на сервере 2 vCPU, а контейнер видит все ядра машины — лишние потоки только съедают память
CPU_THREADS = os.getenv("CPU_THREADS", "2")

# Лимиты тарифов (1 бесплатное видео в 10 дней, остальные платно; админам всё бесплатно). false = без ограничений, для теста.
LIMITS_ENABLED = os.getenv("LIMITS_ENABLED", "true").lower() == "true"


def _ffmpeg_full_dir() -> str | None:
    """На macOS обычный ffmpeg из Homebrew не умеет субтитры, а ffmpeg-full умеет, но лежит не в PATH."""
    for d in ["/opt/homebrew/opt/ffmpeg-full/bin", "/usr/local/opt/ffmpeg-full/bin",
              str(Path.home() / ".homebrew/opt/ffmpeg-full/bin")]:
        if Path(d, "ffmpeg").exists():
            return d
    return None


_full = _ffmpeg_full_dir()
FFMPEG = os.getenv("FFMPEG") or (f"{_full}/ffmpeg" if _full else "ffmpeg")
FFPROBE = os.getenv("FFPROBE") or (f"{_full}/ffprobe" if _full else "ffprobe")

# Бесплатный ключ Pexels для поиска фото (pexels.com/api). Без ключа ищем в Openverse и Wikimedia.
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
PIXABAY_API_KEY = os.getenv("PIXABAY_API_KEY", "").strip()

# Бесплатная локальная ИИ-модель (Ollama). Если Ollama не запущена, бот работает без неё.
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
# Модель, которая видит картинки: проверяет, что найденное фото правда про то, что искали (пусто = не проверять)
OLLAMA_VISION_MODEL = os.getenv("OLLAMA_VISION_MODEL", "qwen3.5:9b").strip()

# Claude API (console.anthropic.com). Если ключ есть — весь ИИ работает через Claude, иначе через Ollama.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5").strip()

# Бесплатный облачный ИИ с OpenAI-совместимым API: NVIDIA NIM, Google Gemini, Groq, OpenRouter, Qwen (DashScope).
# Работает и на сервере, где нет Ollama. Порядок: Claude → этот ИИ → Ollama; кто не ответил, за того отвечает следующий.
# По умолчанию Google Gemini (бесплатный тариф, видит картинки): достаточно вписать LLM_API_KEY из aistudio.google.com
# Моделей можно несколько через запятую: первая занята или исчерпала лимит — отвечает следующая. Flash-Lite первая: отвечает
# за секунду, и бесплатных запросов у неё в разы больше, чем у 3.8 Flash. Сценарий «Видео с нуля» идёт с конца списка — там сильнейшая
LLM_API_URL = (os.getenv("LLM_API_URL") or "https://generativelanguage.googleapis.com/v1beta/openai").strip().rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL = (os.getenv("LLM_MODEL") or "gemini-3.1-flash-lite,gemini-3.5-flash-lite,gemini-3.8-flash").strip()
# модель, которая видит картинки; "none" = кадры и фото не шлём
LLM_VISION_MODEL = (os.getenv("LLM_VISION_MODEL") or LLM_MODEL).strip()
LLM_VISION_MODEL = "" if LLM_VISION_MODEL == "none" else LLM_VISION_MODEL

# Админ-панель: http://localhost:8080 (пусто = выключена)
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "").strip()
ADMIN_HOST = os.getenv("ADMIN_HOST", "127.0.0.1")  # 127.0.0.1 = открывается только на этом компьютере
ADMIN_PORT = int(os.getenv("ADMIN_PORT", "8080"))

# Приложение в Telegram (Mini App). Публичный https-адрес сервера, например https://xxx.up.railway.app (пусто = выключено)
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
WEBAPP_PORT = int(os.getenv("PORT") or 8090)  # PORT задаёт хостинг

WORK_DIR = BASE_DIR / "work"
DICTIONARY_FILE = BASE_DIR / "dictionary.txt"
MODELS_DIR = BASE_DIR / "models"
FONTS_DIR = BASE_DIR / "fonts"
PREVIEWS_DIR = BASE_DIR / "previews"
MUSIC_DIR = BASE_DIR / "music"
SFX_DIR = BASE_DIR / "sfx"  # звуковые эффекты: whoosh/ и pop/ (tools/get_sfx.py)
DB_PATH = Path(os.getenv("DB_PATH") or BASE_DIR / "motionbot.db")  # на сервере — на постоянном диске (/data)

# Лимиты Telegram Bot API
if LOCAL_API_URL:
    MAX_DOWNLOAD_MB = 2000
    MAX_UPLOAD_MB = 2000
else:
    MAX_DOWNLOAD_MB = 20
    MAX_UPLOAD_MB = 50
