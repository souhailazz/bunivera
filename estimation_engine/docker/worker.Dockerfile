FROM pytorch/pytorch:2.7.0-cuda12.8-cudnn9-runtime

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/requirements.txt
COPY backend/requirements.worker.txt /app/requirements.worker.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r /app/requirements.worker.txt

ARG LAYOUTLMV3_MODEL=microsoft/layoutlmv3-base
ENV LAYOUTLMV3_MODEL=${LAYOUTLMV3_MODEL}

# Keep model warm-cache optional. The worker must be buildable and startable for
# native/Excel ingestion without requiring a large network download at image
# build time. Production OCR deployments can opt in with
# --build-arg PRELOAD_LAYOUTLMV3=true and/or use the persistent model volume.
ARG PRELOAD_LAYOUTLMV3=false
RUN if [ "$PRELOAD_LAYOUTLMV3" = "true" ]; then \
      python -c "from transformers import AutoModel, AutoProcessor; import os; m=os.environ.get('LAYOUTLMV3_MODEL','microsoft/layoutlmv3-base'); AutoProcessor.from_pretrained(m, apply_ocr=False); AutoModel.from_pretrained(m)"; \
    else \
      echo "Skipping optional LayoutLMv3 build-time preload"; \
    fi

COPY backend/app /app/app

CMD ["python", "-m", "arq", "app.worker.WorkerSettings"]
