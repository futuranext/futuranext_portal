FROM python:3.12.16-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 COTACAO_DOWNLOAD_DIR=/tmp/cotacao
WORKDIR /app
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock && useradd --uid 10001 --create-home app
COPY app ./app
USER app
EXPOSE 8000
CMD ["uvicorn", "app.service:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
