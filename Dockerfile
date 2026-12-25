# syntax=docker/dockerfile:1.7
# =============================================================================
# PictTrace · 溯影 — image provenance & frame-accurate video matching
# Multi-arch: linux/amd64 (x86_64) + linux/arm64 (aarch64 / ARM Linux)
# Base: Debian bookworm slim + Python 3.12; all Python deps ship wheels for both.
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PICTRACE_DATA_DIR=/app/data \
    PICTRACE_HOST=0.0.0.0 \
    PICTRACE_PORT=8000 \
    PICTRACE_IN_CONTAINER=1 \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai \
    HOME=/tmp

# ffmpeg/ffprobe: video probing, remote storyboard-window frame extraction, yt-dlp muxing
# libglib/libgomp/libgl: OpenCV (rapidocr dependency) + onnxruntime runtime dependencies
# fonts-dejavu-core: labels on comparison sheets
# tini: PID 1 signal forwarding; curl: healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        curl \
        ca-certificates \
        tini \
        fonts-dejavu-core \
        libglib2.0-0 \
        libgomp1 \
        libgl1 \
        libsm6 \
        libxext6 \
        libxrender1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 pictrace \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin pictrace

WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -c "import fastapi, uvicorn, httpx, PIL, cv2, numpy, bs4, lxml, multipart, jieba, onnxruntime; from rapidocr_onnxruntime import RapidOCR; print('deps ok', cv2.__version__, numpy.__version__, onnxruntime.__version__)" \
    && ffmpeg -version | head -n 1 \
    && yt-dlp --version

COPY app ./app
COPY scripts ./scripts
RUN mkdir -p /app/data \
    && chown -R pictrace:pictrace /app

USER pictrace

VOLUME ["/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=6s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PICTRACE_PORT}/api/health" >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host 0.0.0.0 --port ${PICTRACE_PORT:-8000} --proxy-headers --forwarded-allow-ips '*'"]
