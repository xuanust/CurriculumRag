#!/usr/bin/env bash
# ==============================================================================
# CurriculumRAG Linux 2C2G 云服务器一键初始化脚本（幂等，可重复执行）
# 功能：
#   1. 若系统 Swap 小于 1.5GB，自动创建并启用 2GB Swap（写入 /etc/fstab 防重启失效）
#   2. 若未安装 Docker / Docker Compose v2，自动安装
#   3. 写入国内 Docker 镜像加速与容器日志轮转配置（/etc/docker/daemon.json）
# 用法：sudo bash deploy/server_init.sh
# ==============================================================================
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "[ERROR] 请使用 root 或 sudo 运行此脚本：sudo bash deploy/server_init.sh"
  exit 1
fi

echo "=== [1/3] 检查并配置 2G Swap ==="
CURRENT_SWAP_MB=$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 0)
if [ "${CURRENT_SWAP_MB}" -lt 1500 ]; then
  if [ ! -f /swapfile ]; then
    echo "[INFO] 当前 Swap=${CURRENT_SWAP_MB}MB，正在创建 /swapfile (2G)..."
    fallocate -l 2G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=progress
    chmod 600 /swapfile
    mkswap /swapfile
  fi
  swapon /swapfile 2>/dev/null || true
  if ! grep -q '^/swapfile ' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  echo "[OK] Swap 已配置："
  free -h
else
  echo "[OK] 当前 Swap 已充足（${CURRENT_SWAP_MB}MB），跳过创建。"
fi

echo "=== [2/3] 检查并安装 Docker Engine 与 Compose 插件 ==="
if ! command -v docker >/dev/null 2>&1; then
  echo "[INFO] 未检测到 Docker，正在使用官方脚本（阿里云镜像）安装..."
  curl -fsSL https://get.docker.com | sh -s -- --mirror Aliyun
  systemctl enable --now docker
else
  echo "[OK] Docker 已安装：$(docker --version)"
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "[INFO] 正在安装 docker-compose-plugin..."
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -y && apt-get install -y docker-compose-plugin
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y docker-compose-plugin
  elif command -v yum >/dev/null 2>&1; then
    yum install -y docker-compose-plugin
  fi
fi
echo "[OK] $(docker compose version)"

echo "=== [3/3] 配置 Docker 国内镜像加速与日志轮转 ==="
mkdir -p /etc/docker
DAEMON_JSON="/etc/docker/daemon.json"
if [ -f "${DAEMON_JSON}" ]; then
  cp "${DAEMON_JSON}" "${DAEMON_JSON}.bak.$(date +%Y%m%d%H%M%S)"
  echo "[INFO] 已备份原 daemon.json。"
fi
cat > "${DAEMON_JSON}" <<'EOF'
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://docker.1ms.run",
    "https://docker.xuanyuan.me"
  ],
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "20m",
    "max-file": "3"
  }
}
EOF
systemctl daemon-reload
systemctl restart docker

echo "[OK] 服务器初始化完成！接下来请按 docs/云服务器部署指南.md 继续上传数据快照、配置 .env 并执行 docker compose up -d --build。"
