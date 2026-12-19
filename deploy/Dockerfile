FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY configs ./configs
COPY scripts ./scripts
COPY README.md ./README.md
COPY .env.example ./.env.example

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin gateway \
    && mkdir -p /data \
    && chown -R gateway:gateway /app /data

ENV MEMORY_GATEWAY_BASE_DIR=/app \
    MEMORY_GATEWAY_DATA_DIR=/data \
    MEMORY_GATEWAY_DB_PATH=/data/memory_gateway.db \
    MEMORY_GATEWAY_OBJECT_DIR=/data/objects \
    MEMORY_GATEWAY_VECTOR_PATH=/data/vectors.json \
    MEMORY_GATEWAY_HARNESS_DIR=/app/configs/harness \
    MEMORY_GATEWAY_POLICY_DIR=/app/configs/policies \
    MEMORY_GATEWAY_PROFILE=local \
    PYTHONPATH=/app

USER gateway
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).read()"

CMD ["python", "-m", "uvicorn", "app.core.main:app", "--host", "0.0.0.0", "--port", "8000"]
