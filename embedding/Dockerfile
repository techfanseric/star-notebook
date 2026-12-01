FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TOKENIZERS_PARALLELISM=false
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt

FROM runtime
COPY server.py model_files.py check.py ./
USER 65532:65532
EXPOSE 8080
HEALTHCHECK --interval=15s --start-period=20s --timeout=3s CMD ["python","-c","from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/health',timeout=2).close()"]
CMD ["python", "server.py"]
