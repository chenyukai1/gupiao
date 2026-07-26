# syntax=docker/dockerfile:1
FROM python:3.9-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ASHARE_QUANT_ROOT=/app \
    ASHARE_QUANT_DB=/app/a_stock.db \
    ASHARE_QUANT_REPORTS=/app/reports \
    ASHARE_QUANT_P5_SETTINGS=/app/p5_settings.json \
    ASHARE_QUANT_AUTH_CONFIG=/app/auth_config.json \
    ASHARE_QUANT_AI_CONFIG=/app/ai_config.json \
    ASHARE_QUANT_HOST=0.0.0.0 \
    ASHARE_QUANT_PORT=5000 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential \
        gcc \
        g++ \
        gfortran \
        libopenblas-dev \
        libsqlite3-dev \
        curl \
        tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt pyproject.toml README.md ./
COPY src ./src

RUN python -m pip install --no-cache-dir --upgrade pip setuptools wheel \
    && python -m pip install --no-cache-dir -e . \
    && mkdir -p /app/reports

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=5 \
  CMD curl -fsS http://127.0.0.1:5000/login >/dev/null || exit 1

CMD ["python", "-m", "ashare_quant", "web"]
