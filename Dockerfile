# AI Clipping Studio - container for a Linux VPS (works on x86-64 and ARM, e.g. Hetzner CAX).
#
#   docker compose up -d --build        (see docs/VPS.md)
#
# Speech-to-text uses Groq's cloud Whisper here (no Apple GPU on a server),
# so GROQ_API_KEY must be set in .env.
FROM python:3.13-slim

# ffmpeg for all video work; open fonts so captions render without macOS fonts.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core fonts-liberation ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY clipstudio ./clipstudio
COPY profiles ./profiles
COPY hooks ./hooks
COPY assets ./assets
COPY tools ./tools
COPY config.yaml NOTICE ./

# Runs as a normal user, not root.
RUN useradd --create-home --uid 1000 studio && mkdir -p data out && chown -R studio:studio /app
USER studio

ENV PYTHONUNBUFFERED=1
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=10s --start-period=60s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/static/style.css', timeout=5)"

CMD ["python", "-m", "clipstudio", "run"]
