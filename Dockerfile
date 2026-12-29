# syntax=docker/dockerfile:1.7

ARG NODE_IMAGE=node:22-bookworm-slim
ARG PYTHON_IMAGE=python:3.12-slim

FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS admin-builder
WORKDIR /src/admin
COPY admin/ ./
RUN --mount=type=cache,target=/root/.npm \
    npm ci --no-audit --no-fund \
    && npm run build \
    && test -s dist/index.html

FROM ${PYTHON_IMAGE} AS backend-deps
ARG HEART_EXTRAS="v2_3,v2_4,media"
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /build
COPY pyproject.toml ./
RUN python - "${HEART_EXTRAS}" <<'PY' > /tmp/requirements.txt
import sys
import tomllib

project = tomllib.load(open("pyproject.toml", "rb"))["project"]
extras = [item.strip() for item in sys.argv[1].split(",") if item.strip()]
optional = project.get("optional-dependencies", {})
missing = [item for item in extras if item not in optional]
if missing:
    raise SystemExit("unknown Heart extras: " + ", ".join(missing))
requirements = list(project.get("dependencies", []))
for extra in extras:
    requirements.extend(optional[extra])
for requirement in requirements:
    print(requirement)
PY
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && pip check

FROM ${PYTHON_IMAGE} AS runtime
ARG HEART_VERSION
LABEL org.opencontainers.image.title="Heart" \
      org.opencontainers.image.description="Heart AI orchestration gateway" \
      org.opencontainers.image.version="${HEART_VERSION}"

ENV TZ=Asia/Shanghai \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PATH="/opt/venv/bin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    HOME=/data \
    MEMORY_GATEWAY_PROFILE=local \
    MEMORY_GATEWAY_BASE_DIR=/app \
    MEMORY_GATEWAY_DATA_DIR=/data \
    MEMORY_GATEWAY_DB_PATH=/data/memory_gateway.db \
    MEMORY_GATEWAY_OBJECT_DIR=/data/objects \
    MEMORY_GATEWAY_VECTOR_PATH=/data/vectors.json \
    MEMORY_GATEWAY_HARNESS_DIR=/app/configs/harness \
    MEMORY_GATEWAY_POLICY_DIR=/app/configs/policies \
    HEART_UPSTREAM_HOST=127.0.0.1 \
    HEART_UPSTREAM_PORT=8000 \
    HEART_ENABLE_WORKER=false

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      nginx supervisor curl gettext-base ca-certificates tzdata; \
    rm -rf /var/lib/apt/lists/* /etc/nginx/sites-enabled/default /etc/nginx/conf.d/*; \
    mkdir -p /app /app/run/nginx /data /etc/nginx/conf.d /etc/nginx/templates \
      /var/lib/nginx/body /var/lib/nginx/fastcgi /var/lib/nginx/proxy \
      /var/lib/nginx/scgi /var/lib/nginx/uwsgi /var/log/nginx; \
    sed -i -E '/^[[:space:]]*user[[:space:]]+www-data;/d; s|^[[:space:]]*pid[[:space:]]+[^;]*;|pid /app/run/nginx.pid;|' /etc/nginx/nginx.conf; \
    groupadd --gid 10001 heart; \
    useradd --uid 10001 --gid heart --home-dir /data --no-create-home --shell /usr/sbin/nologin heart; \
    chown -R heart:heart /app /data /var/lib/nginx /var/log/nginx /etc/nginx/conf.d /etc/nginx/templates

WORKDIR /app
COPY --from=backend-deps --chown=10001:10001 /opt/venv /opt/venv
COPY --chown=10001:10001 pyproject.toml /app/pyproject.toml
COPY --chown=10001:10001 app/ /app/app/
COPY --chown=10001:10001 configs/ /app/configs/
COPY --chown=10001:10001 migrations/ /app/migrations/
COPY --chown=10001:10001 scripts/ /app/scripts/
COPY --chown=10001:10001 --from=admin-builder /src/admin/dist/ /app/admin/
COPY --chown=10001:10001 deploy/nginx/ /etc/nginx/templates/
COPY deploy/supervisord.conf /etc/supervisor/supervisord.conf
COPY --chmod=755 deploy/scripts/ /usr/local/bin/

EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=5s --start-period=180s --retries=5 \
  CMD ["/usr/local/bin/healthcheck.sh"]
USER heart
CMD ["/usr/bin/supervisord", "-c", "/etc/supervisor/supervisord.conf", "-n"]
