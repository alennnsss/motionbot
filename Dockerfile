FROM python:3.12-slim
# ffmpeg из Debian собран с libass (субтитры); libgl1/libegl1/libgles2/libglib — для mediapipe (вырезка человека)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libegl1 libgles2 libglib2.0-0 fontconfig \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
# torch для GigaAM: сборка под процессор, обычная тянет библиотеки видеокарт на несколько ГБ
RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -r requirements.txt
# модель Whisper (1,6 ГБ) зашита в образ: постоянный диск /data для неё слишком мал
ARG WHISPER_MODEL=large-v3-turbo
ENV HF_HOME=/opt/hf
RUN python -c "from faster_whisper import download_model; download_model('${WHISPER_MODEL}')"
# GigaAM (1,6 ГБ) тоже в образе, версия закреплена в config.py
COPY config.py .
RUN python -c "from huggingface_hub import snapshot_download; from config import GIGAAM_MODEL as m, GIGAAM_REVISION as r; snapshot_download(m, revision=r)"
# голоса диктора для «Видео с нуля» (около 240 МБ)
RUN mkdir voices && python -m piper_tts.download_voices --download-dir voices ru_RU-denis-medium ru_RU-dmitri-medium kk_KZ-issai-high
COPY . .
# голос не заработал — сборка падает, старая версия бота продолжает работать
RUN python tools/voice_check.py
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
