FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    REEL2LLM_DATA_DIR=/data HF_HOME=/models ALLOW_BROWSER_COOKIES=false PORT=8000

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the speech + OCR models into the image so the first request isn't slow.
RUN python -c "from faster_whisper import WhisperModel; [WhisperModel(m, device='cpu', compute_type='int8') for m in ('tiny', 'base')]" \
 && python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR()"

COPY reel2llm ./reel2llm
COPY static ./static

RUN useradd -m app && mkdir -p /data && chown -R app /data /models
USER app

EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
# One process (jobs are tracked in memory), several threads for concurrent requests.
CMD gunicorn "reel2llm.server:create_app()" -w 1 --threads 4 -b 0.0.0.0:$PORT --timeout 300
