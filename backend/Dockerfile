FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs poppler-utils tesseract-ocr tesseract-ocr-eng ghostscript \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml requirements.lock ./
COPY src ./src
COPY scanner_engine ./scanner_engine
RUN --mount=type=secret,id=ca_bundle,target=/run/secrets/ca_bundle,required=false \
    if [ -s /run/secrets/ca_bundle ]; then export PIP_CERT=/run/secrets/ca_bundle; fi; \
    pip install --no-cache-dir --require-hashes -r requirements.lock \
    && pip install --no-cache-dir --no-deps . \
    && node --check scanner_engine/v44_runner.cjs \
    && node --check scanner_engine/v44_engine.cjs \
    && command -v pdftoppm && command -v tesseract && command -v gs
RUN groupadd --system --gid 10001 forge \
    && useradd --system --uid 10001 --gid forge --home-dir /app --no-create-home forge \
    && mkdir -p /app/data/documents \
    && chown -R forge:forge /app/data
ENV PYTHONPATH=/app/src
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=3)"]
CMD ["uvicorn","forge_backend.main:app","--host","0.0.0.0","--port","8000","--no-access-log"]
