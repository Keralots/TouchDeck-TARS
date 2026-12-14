FROM python:3.12-slim

# libopus for the codec binding, ffmpeg for the voice effects.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libopus0 ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY tars ./tars
RUN pip install --no-cache-dir ".[tts-local]"

# The example runs as is; mount your own over it to change anything.
COPY config.example.yaml ./config.yaml

# Memory (data/tars.db, relative to the config) and Piper voices (~/piper-voices)
# both land in the /app/data volume.
ENV HOME=/app/data \
    TARS_AUTH_TOKEN="" \
    PYTHONUNBUFFERED=1

EXPOSE 8000 8003
CMD ["python", "-m", "tars", "--config", "/app/config.yaml"]
