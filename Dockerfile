# v0.4 UI build (Node is build-time only; the runtime image stays Python-only).
FROM node:22.12-slim AS ui
WORKDIR /build/ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
RUN npm run build

FROM python:3.12.7-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    abcde cdparanoia cd-discid flac ffmpeg eject ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir PyYAML==6.0.3
WORKDIR /app
COPY uarm/ /app/uarm/
COPY --from=ui /build/uarm/static/ui /app/uarm/static/ui
ENV UARM_STATE=/state
# Recorded so the dashboard can compare this image with the host services.
ARG UARM_BUILD_COMMIT=
ARG UARM_BUILD_TAG=
ENV UARM_BUILD_COMMIT=$UARM_BUILD_COMMIT UARM_BUILD_TAG=$UARM_BUILD_TAG
USER 1000:1000
CMD ["python", "-m", "uarm.web"]
