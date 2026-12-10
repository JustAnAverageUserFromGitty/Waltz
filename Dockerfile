# Waltz in Docker: the PC side (server.py) in a container. Your phone opens it in Safari.
#   docker compose up -d        (see docker-compose.yml)
FROM python:3.12-slim

# Deno: yt-dlp uses it for YouTube's player code, and Waltz for its PO token helper
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tzdata ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 1000 waltz \
    && python -m venv /opt/venv && chown -R waltz /opt/venv
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /app
COPY requirements.txt .
USER waltz
RUN pip install --no-cache-dir -r requirements.txt
USER root
COPY . .
# In Docker, new versions come as new images (docker compose pull), not by Waltz updating itself.
RUN rm -f service/update_from.txt && mkdir -p data && chown -R waltz /app
USER waltz

ENV WALTZ_HOST=0.0.0.0 \
    PORT=8765 \
    WALTZ_PASSWORD_FILE=/app/data/PASSWORD.txt \
    WALTZ_SHOW_NEW_PASSWORD=1 \
    WALTZ_DISCORD=0 \
    TUNES_SERVICE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
VOLUME /app/data
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/ping', timeout=4)"
CMD ["sh", "/app/docker-entrypoint.sh"]
