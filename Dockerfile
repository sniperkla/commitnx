FROM python:3.13-slim

WORKDIR /app

# Install cryptography for OpenSSL-backed AES-256-GCM secret encryption at rest
RUN pip install --no-cache-dir cryptography

COPY crypto_util.py telegram_notify.py db.py analyzer.py github_sync.py server.py ./
COPY static/ ./static/

ENV NXNATIVE_NEWS_HOST=0.0.0.0 \
    NXNATIVE_NEWS_PORT=8765 \
    NXNATIVE_NEWS_DB_PATH=/data/nxnative_news.db \
    NXNATIVE_NEWS_NO_BROWSER=1 \
    PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 8765

CMD ["python3", "server.py"]
