# Multi-stage production Dockerfile for Nexus Agent OS Backend
FROM python:3.11-slim AS builder

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

COPY backend /build/backend
RUN /opt/venv/bin/pip install --no-cache-dir --no-deps /build/backend


FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    NEXUS_DATA_DIR="/app/data" \
    NEXUS_KEYS_DIR="/app/keys" \
    NEXUS_TEMPLATES_DIR="/app/templates" \
    NEXUS_HOST="0.0.0.0" \
    NEXUS_PORT="8000"

RUN groupadd --gid 10001 nexus \
    && useradd --uid 10001 --gid 10001 --shell /sbin/nologin --create-home nexus

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY templates /app/templates
COPY examples /app/examples

RUN mkdir -p /app/data /app/keys \
    && chown -R 10001:10001 /app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"

CMD ["nexus", "serve", "--host", "0.0.0.0", "--port", "8000"]
