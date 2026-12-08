# The studio in one container: the site, the queue, the worker API, ffmpeg and the Codex CLI.
# Build from the repository root: docker compose up -d --build
FROM python:3.12-slim

# Official Codex CLI release, checked by its sha256 (x86_64 only; set CODEX_VERSION="" to skip it).
ARG CODEX_VERSION=0.174.0
ARG CODEX_SHA256=f724403204e9c42ce4d4f7d4a3de15b1d7aadb267cd0dd86e1f8d6e6da54aca1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl bubblewrap \
 && rm -rf /var/lib/apt/lists/*

RUN if [ -n "$CODEX_VERSION" ]; then \
      curl -fsSL -o /tmp/codex.tgz "https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-x86_64-unknown-linux-musl.tar.gz" \
      && echo "${CODEX_SHA256}  /tmp/codex.tgz" | sha256sum -c - \
      && tar -xzf /tmp/codex.tgz -C /tmp \
      && install -m 755 /tmp/codex-x86_64-unknown-linux-musl /usr/local/bin/codex \
      && rm -f /tmp/codex.tgz /tmp/codex-x86_64-unknown-linux-musl; \
    fi

RUN useradd --uid 10001 --create-home --home-dir /home/studio studio \
 && mkdir -p /data /codex-home \
 && chown studio:studio /data /codex-home

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY studio ./studio
COPY tools ./tools

ENV PYTHONUNBUFFERED=1 \
    STUDIO_DATA_DIR=/data \
    STUDIO_CODEX_HOME=/codex-home \
    CODEX_HOME=/codex-home \
    STUDIO_CODEX_BIN=/usr/local/bin/codex \
    STUDIO_FFMPEG=ffmpeg

USER studio
VOLUME ["/data", "/codex-home"]
EXPOSE 8795
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8795/healthz', timeout=4).status == 200 else 1)"

# One worker on purpose: the queue wake-ups and the Codex process live in this process.
CMD ["uvicorn", "studio.app:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8795", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header", "--timeout-keep-alive", "30"]
