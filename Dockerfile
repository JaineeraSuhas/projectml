# IDCFSS - production image (website + API in one container)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    ENVIRONMENT=production \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Keep the repo layout: backend/ and frontend/ side by side (the server looks for ../frontend)
COPY backend/ /app/backend/
COPY frontend/ /app/frontend/

# Do not run as root
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app
WORKDIR /app/backend

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.getenv('PORT','8000'), timeout=4)"

# One worker on purpose: sessions are kept in memory (see DEPLOYMENT.md).
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
