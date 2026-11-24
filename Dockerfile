FROM denoland/deno:bin-2.9.8 AS deno
FROM python:3.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN groupadd --gid 10001 unmarked \
    && useradd --uid 10001 --gid 10001 --no-create-home unmarked \
    && install -d -o unmarked -g unmarked -m 0750 /spool
COPY pyproject.toml requirements.txt ./
COPY unmarked ./unmarked
RUN pip install -r requirements.txt && pip install --no-deps .
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001:10001
CMD ["python", "-m", "unmarked.bot"]

FROM base AS processor
USER root
RUN apt-get update \
    && apt-get install --no-install-recommends -y ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=deno /deno /usr/local/bin/deno
USER 10001:10001
CMD ["python", "-m", "unmarked.processor"]

FROM base AS app
