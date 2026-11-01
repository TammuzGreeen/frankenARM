FROM python:3.12.7-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    abcde cdparanoia cd-discid flac ffmpeg eject ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir PyYAML==6.0.3
WORKDIR /app
COPY uarm/ /app/uarm/
ENV UARM_STATE=/state UARM_BENCHMARK_STATE_ROOT=/state/benchmark
USER 1000:1000
CMD ["python", "-m", "uarm.web"]
