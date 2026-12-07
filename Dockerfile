# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first so this layer caches across code edits.
COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY main.py ./
COPY mafia ./mafia

# No secret ever enters a layer: keys arrive at runtime via --env-file or compose.
# The game only needs to read its own source, so drop to an unprivileged user.
RUN useradd --create-home --uid 10001 mafia \
    && chown -R mafia:mafia /app
USER mafia

ENTRYPOINT ["python3", "main.py"]
# Player count, overridable at runtime: `docker run ... mafia 8`.
CMD ["7"]
