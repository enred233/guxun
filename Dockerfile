FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OPENAI_USAGE_LOG=/app/data/openai-usage.jsonl

WORKDIR /app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY scoring/ /tmp/scoring/
RUN pip install --no-cache-dir /tmp/scoring && rm -rf /tmp/scoring

COPY backend/app/ ./app/
RUN groupadd --gid 10001 guxun \
    && useradd --uid 10001 --gid guxun --no-create-home guxun \
    && mkdir -p /app/data /app/logs \
    && chown guxun:guxun /app/data /app/logs

USER guxun
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/v1/health', timeout=3).close()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
