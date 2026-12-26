#!/usr/bin/env bash
# ==============================================================================
# CurriculumRAG SQLite 在线一致性备份脚本（支持 WAL 模式，适合 crontab 每日执行）
# 用法：
#   bash /opt/curriculum-rag/deploy/backup_db.sh
# 每日凌晨 03:30 定时备份示例（crontab -e）：
#   30 3 * * * /bin/bash /opt/curriculum-rag/deploy/backup_db.sh >> /opt/curriculum-rag/backups/backup.log 2>&1
# ==============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/curriculum-rag}"
DATA_DIR="${APP_DIR}/data"
BACKUP_DIR="${APP_DIR}/backups"
CONTAINER_NAME="${CONTAINER_NAME:-curriculum-rag-api}"
KEEP_COUNT="${KEEP_COUNT:-7}"

mkdir -p "${BACKUP_DIR}"
TS="$(date +%Y%m%d-%H%M%S)"
TMP_SNAP="${BACKUP_DIR}/curriculum-${TS}.db"
OUT_GZ="${TMP_SNAP}.gz"

if docker ps --format '{{.Names}}' | grep -qx "${CONTAINER_NAME}"; then
  echo "[INFO] 容器运行中，使用容器内 sqlite3.backup() 导出一致性快照..."
  docker exec "${CONTAINER_NAME}" python -c "
import sqlite3
src = sqlite3.connect('/app/backend/data/curriculum.db')
dst = sqlite3.connect('/app/backend/data/.backup_tmp.db')
src.backup(dst)
dst.close()
src.close()
"
  mv "${DATA_DIR}/.backup_tmp.db" "${TMP_SNAP}"
elif [ -f "${DATA_DIR}/curriculum.db" ]; then
  echo "[INFO] 容器未运行，直接快照宿主机数据库..."
  python3 -c "
import sqlite3
src = sqlite3.connect('${DATA_DIR}/curriculum.db')
dst = sqlite3.connect('${TMP_SNAP}')
src.backup(dst)
dst.close()
src.close()
"
else
  echo "[ERROR] 未找到数据库文件：${DATA_DIR}/curriculum.db"
  exit 1
fi

gzip -9 "${TMP_SNAP}"
echo "[OK] 备份完成：${OUT_GZ} ($(du -h "${OUT_GZ}" | cut -f1))"

# 仅保留最近 KEEP_COUNT 份备份，防止 2C2G 小硬盘占满
ls -1t "${BACKUP_DIR}"/curriculum-*.db.gz 2>/dev/null | tail -n +"$((KEEP_COUNT + 1))" | xargs -r rm -f
echo "[OK] 已保留最近 ${KEEP_COUNT} 份备份。"
