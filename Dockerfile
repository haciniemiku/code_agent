FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY agent_runtime ./agent_runtime

RUN python -m pip install --upgrade pip \
    && python -m pip install .

RUN useradd --create-home --shell /bin/sh appuser

USER appuser
WORKDIR /workspace

ENTRYPOINT ["agent-runtime"]
