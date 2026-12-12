FROM python:3.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libstdc++6 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -u 10001 -M -s /usr/sbin/nologin hyper && install -d -o hyper -g hyper -m 0700 /data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && python -c 'import libtorrent'
COPY --chown=hyper:hyper hyper ./hyper
USER hyper
EXPOSE 3000 6881/tcp 6881/udp
HEALTHCHECK --interval=20s --timeout=5s --start-period=12s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:3000/health',timeout=3)"
CMD ["uvicorn","hyper.api:app","--host","0.0.0.0","--port","3000","--no-access-log","--no-proxy-headers","--limit-concurrency","100","--h11-max-incomplete-event-size","65536"]
