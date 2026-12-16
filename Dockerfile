FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    STORE_PATH=/data/snapshots.jsonl \
    ENABLE_POLLER=0 \
    REFRESH_MODE=auto

# Copy project metadata + sources, then install the local package.
COPY pyproject.toml README.md requirements.txt main.py ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir .

RUN mkdir -p /data

EXPOSE 8080

# Railway sets PORT; cashflow.web binds 0.0.0.0:$PORT
CMD ["python", "main.py"]
