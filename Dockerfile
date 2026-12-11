# Switch Board runner. Built on the VPS by deploy/docker-compose.yml.
# The image holds code only. Keys and webhook addresses come from
# deploy/switchboard.env at run time and are never baked in.
FROM python:3.12.7-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Australia/Perth

WORKDIR /app
COPY switchboard ./switchboard
COPY jobs.json ./jobs.json
COPY app ./app

RUN useradd --system --uid 10002 --no-create-home switchboard \
    && mkdir -p /data && chown switchboard /data
USER switchboard

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8200/livez', timeout=4)"

CMD ["python", "-m", "switchboard"]
