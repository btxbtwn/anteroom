FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir "httpx==0.28.1"

COPY .github/scripts/hosted-health-signal.py /app/hosted-health-signal.py
COPY deploy/gcp-watchdog/watchdog.py /app/watchdog.py

RUN useradd --create-home --uid 10001 watchdog
USER watchdog

ENTRYPOINT ["python", "/app/watchdog.py"]
