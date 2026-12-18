# Standalone CUDA container for Novel Engine's GPU media microservice (ADR-028).
# Keeps Core's API container small and CPU-only.
FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    GPU_SERVICE_HOST=0.0.0.0 \
    GPU_SERVICE_PORT=8090

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN pip3 install --no-cache-dir fastapi uvicorn httpx pydantic cryptography pillow

COPY gpu_service /app/gpu_service

EXPOSE 8090
CMD ["python3", "-m", "gpu_service"]
