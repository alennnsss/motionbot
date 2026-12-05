FROM python:3.12-slim
# ffmpeg из Debian собран с libass (субтитры); libgl1/libegl1/libgles2/libglib — для mediapipe (вырезка человека)
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libegl1 libgles2 libglib2.0-0 fontconfig \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# модель Whisper (1,6 ГБ) зашита в образ: постоянный диск /data для неё слишком мал
ARG WHISPER_MODEL=large-v3-turbo
ENV HF_HOME=/opt/hf
RUN python -c "from faster_whisper import download_model; download_model('${WHISPER_MODEL}')"
COPY . .
ENV PYTHONUNBUFFERED=1
CMD ["python", "bot.py"]
