# Agents 后端：API + Celery worker 共用镜像
#
# uv.lock 在 Linux 会把 torch 解析成 CUDA（nvidia-cufft 等数 GB）。
# 正确顺序：
#   1) 先装官方 CPU 版 torch/torchvision
#   2) 再装「去掉 cuda/nvidia/torch 行」后的其余依赖
# 若反过来，unstructured-inference 解析依赖时仍会从 PyPI 拉 CUDA torch。
#
# BuildKit cache mount：同一台机器多次重试时，已下过的 wheel 可复用，不必每次从零下。
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# 国内构建常连不上 deb.debian.org → exit 100；先换成阿里云 Debian 镜像
RUN set -eux; \
    if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
      sed -i 's/deb.debian.org/mirrors.aliyun.com/g; s/security.debian.org/mirrors.aliyun.com/g' \
        /etc/apt/sources.list.d/debian.sources; \
    elif [ -f /etc/apt/sources.list ]; then \
      sed -i 's/deb.debian.org/mirrors.aliyun.com/g; s/security.debian.org/mirrors.aliyun.com/g' \
        /etc/apt/sources.list; \
    fi; \
    apt-get update && apt-get install -y --no-install-recommends \
      curl \
      build-essential \
      libmagic1 \
      poppler-utils \
      tesseract-ocr \
      tesseract-ocr-chi-sim \
      libgl1 \
      libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_HTTP_TIMEOUT=300 \
    PYTHONPATH=/app/server \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv /app/.venv \
    && uv pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu \
    && uv export --frozen --no-dev --no-emit-project --no-hashes -o /tmp/req.txt \
    && grep -vE '^(torch|torchvision|triton|nvidia-|cuda-)' /tmp/req.txt > /tmp/req-nocuda.txt \
    && uv pip install -r /tmp/req-nocuda.txt

COPY server ./server

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
