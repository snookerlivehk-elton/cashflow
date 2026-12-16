FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    STORE_PATH=/data/snapshots.jsonl \
    ENABLE_POLLER=0

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

RUN mkdir -p /data

EXPOSE 8080

# Railway injects PORT; web binds 0.0.0.0:$PORT
CMD ["sh", "-c", "python -m cashflow.web"]
