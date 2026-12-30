# 平台后端。跑测试脚本和打开浏览器测网页都在这个容器里，所以带 pytest、Chromium 和中文字体。
FROM python:3.12-slim-bookworm

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
ARG HF_ENDPOINT=
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app HF_HOME=/opt/hf PLAYWRIGHT_BROWSERS_PATH=/opt/playwright

RUN apt-get update \
    && apt-get install -y --no-install-recommends tini fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# 先只装依赖：改代码后重新打包不用再装一遍。torch 用不带显卡的版本，小很多
COPY requirements.txt deploy/constraints.txt /tmp/
RUN pip install --no-cache-dir torch==2.15.0 --index-url "$TORCH_INDEX_URL" --extra-index-url "$PIP_INDEX_URL" \
    && pip install --no-cache-dir -i "$PIP_INDEX_URL" -r /tmp/requirements.txt -c /tmp/constraints.txt
# libatomic1：playwright 自带的 node 要用，精简版系统里没有
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/*
# 知识库用的向量模型（约 100 MB）打进镜像，运行时不用再联网下载。先试官网，连不上再用国内镜像
RUN for url in ${HF_ENDPOINT:-https://huggingface.co https://hf-mirror.com}; do \
        HF_ENDPOINT="$url" python -c "from sentence_transformers import SentenceTransformer as S; S('BAAI/bge-small-zh-v1.5')" && exit 0; \
    done; exit 1

COPY back ./back
COPY resources ./resources
COPY target_demo_app ./target_demo_app
# AI 写的测试脚本会在这里执行：不用 root
RUN useradd -m app && mkdir -p /app/data && chown -R app /app/data /opt/hf
USER app
ENV HF_HUB_OFFLINE=1
EXPOSE 18000
ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "back.api:app", "--host", "0.0.0.0", "--port", "18000", "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "20"]
