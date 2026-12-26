# ==============================================================================
# CurriculumRAG 多阶段构建 Dockerfile（单容器直出 Vue 3 + FastAPI）
# - Stage 1：在 Node 20 Alpine 中构建 frontend/dist
# - Stage 2：基于 Python 3.12 Slim 打包后端代码、规则、基线与 PDF 原件
# 说明：运行数据目录 /app/backend/data 通过宿主机卷挂载，严禁打入镜像。
# ==============================================================================

# ---- Stage 1: 构建 Vue 3 前端静态产物 ----
FROM node:20-alpine AS web-builder

ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /web

COPY frontend/package*.json ./
RUN npm config set registry "${NPM_REGISTRY}" && npm ci

COPY frontend/ ./
RUN npm run build

# ---- Stage 2: FastAPI 生产运行镜像 ----
FROM python:3.12-slim

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先单独复制并安装依赖，利用构建缓存避免改业务代码时重装
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir \
    -i "${PIP_INDEX_URL}" \
    --extra-index-url https://pypi.org/simple \
    -r /app/backend/requirements.txt

# 复制后端代码、解析规则、官方基线、培养方案 PDF 原件与前端 dist
COPY backend/app /app/backend/app
COPY backend/parse_rules /app/backend/parse_rules
COPY baselines /app/baselines
COPY docs/*.pdf /app/docs/
COPY --from=web-builder /web/dist /app/frontend/dist

# 创建数据挂载点（运行时由 docker-compose 挂载宿主机 ./data）
RUN mkdir -p /app/backend/data

WORKDIR /app/backend
EXPOSE 8000

# 本地存活健康检查（零外部模型请求）
HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=4).status==200 else 1)"

# 2C2G 单机固定 --workers 1，避免多进程重复缓存 numpy 矩阵与 BM25 索引
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips=*"]
