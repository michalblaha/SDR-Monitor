FROM python:3.13-slim-bookworm AS runtime
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN mkdir -p /detection && pip install --no-cache-dir -r requirements.txt

FROM runtime AS detector
COPY common.py probe.py radio.py detector.py ./

FROM runtime AS scanner
RUN apt-get update && apt-get install -y --no-install-recommends hackrf rtl-433 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /data /analysis && chown 1000:1000 /analysis && chmod 2770 /analysis

COPY *.py ./
COPY web ./web

FROM node:22-bookworm-slim AS ai
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g @openai/codex@0.180.0 \
    && mkdir -p /analysis /home/node/.codex \
    && chown node:node /analysis /home/node/.codex && chmod 2770 /analysis && chmod 700 /home/node/.codex
COPY common.py probe.py ai_contract.py ai_worker.py ./
USER node
