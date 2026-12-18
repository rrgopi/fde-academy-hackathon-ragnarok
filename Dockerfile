FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Tesseract handles scanned documents; ffmpeg supports audio transcription.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv
COPY app/requirements.txt ./app/requirements.txt
RUN pip install --no-cache-dir -r app/requirements.txt \
    && useradd --create-home --uid 10001 appuser

# Keep hackathon/ in the build context: app imports its ingestion and retrieval code.
COPY --chown=appuser:appuser . .
# /srv itself is created by root. The app writes readings of changed files to ingest_cache/.
RUN mkdir -p ingest_cache && chown appuser:appuser /srv ingest_cache
USER appuser

# Configure the Azure Container Apps ingress target to 8000. App Service can
# provide WEBSITES_PORT; PORT is also supported for other container hosts.
EXPOSE 8000

# Configure LLM_CHAIN and provider API keys in Azure app settings/secrets.
CMD ["sh", "-c", "exec uvicorn app.app:app --host 0.0.0.0 --port \"${WEBSITES_PORT:-${PORT:-8000}}\""]
