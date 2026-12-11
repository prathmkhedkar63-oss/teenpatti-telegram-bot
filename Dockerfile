FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONOPTIMIZE=2 \
    MALLOC_CONF="narenas:1,dirty_decay_ms:250,muzzy_decay_ms:250"

RUN apt-get update && apt-get install -y --no-install-recommends \
    libjemalloc2 \
    libjpeg62-turbo \
    zlib1g \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

ENV LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libjemalloc.so.2

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "-OO", "-m", "scripts.run_all"]
