FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY apps/api/requirements.txt apps/api/requirements-cloud.txt /app/apps/api/
RUN pip install -r /app/apps/api/requirements-cloud.txt \
    && useradd -m -u 10001 -s /usr/sbin/nologin appuser \
    && install -d -o appuser -g appuser /app/storage/local
COPY package.json /app/
COPY storage/templates /app/storage/templates
COPY apps/api/alembic.ini /app/apps/api/
COPY apps/api/alembic /app/apps/api/alembic
COPY apps/api/app /app/apps/api/app
USER appuser
WORKDIR /app/apps/api
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--no-access-log"]
