# Twinge sandbox image: one throwaway container per hosted run.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --quiet uv

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY twinge ./twinge
RUN pip install --quiet . && useradd --create-home --uid 10001 twinge

USER twinge
WORKDIR /tmp
CMD ["python", "-m", "twinge.server.job", "--help"]
