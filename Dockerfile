FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MISE_DB_PATH=/data/mise.db

WORKDIR /app
COPY pyproject.toml README.md ./
COPY mise ./mise
RUN pip install --no-cache-dir . && useradd --uid 568 --create-home mise && mkdir -p /data && chown mise /data

USER mise
VOLUME /data
EXPOSE 9925
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9925/api/health')"
CMD ["uvicorn", "mise.main:app", "--host", "0.0.0.0", "--port", "9925", "--proxy-headers"]
