FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install optional OCR CLI tool (Tesseract) if you plan to run real OCR in container.
# Remove this block if only PDF text extraction + Redis/Celery orchestration is needed.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md LICENSE ./
COPY omnidocs ./omnidocs
COPY deploy ./deploy
COPY samples ./samples

RUN pip install --upgrade pip && pip install ".[pdf,worker,neo4j]"

CMD ["python", "-m", "omnidocs.cli", "demo", "--out-dir", "/data/demo_output"]
