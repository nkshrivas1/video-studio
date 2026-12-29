FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data \
    DB_BACKEND=postgres

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    curl \
    fonts-dejavu-core \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py auth.py mailer.py pg_store.py s3_store.py jobs.py processor.py auto_editor.py motion_graphics.py audio_director.py scene_schema.py cache_manager.py composition_renderer.py template_library.py timeline_exporter.py ./
COPY renderers ./renderers
COPY ai_providers ./ai_providers
COPY static ./static

RUN mkdir -p /app/data/uploads /app/data/outputs /app/data/cache /app/data/style_refs

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health/ready || exit 1

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
