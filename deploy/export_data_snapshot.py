"""本地导出干净的云服务器部署数据库快照（不修改本地正在使用的 curriculum.db）。

执行步骤：
1. 使用 sqlite3.backup() 对 backend/data/curriculum.db 做 WAL 一致性快照；
2. 在快照副本中清理临时测试账号（默认 test_se23）及其会话/消息/成绩记录；
3. 将 documents.file_path 中的 Windows 绝对路径标准化为跨平台相对路径 ../docs/<文件名>；
4. 执行 VACUUM 与 PRAGMA integrity_check，校验核心表记录数；
5. 打包输出 deploy_bundle/crag-data-snapshot.tar.gz（含 curriculum.db 与可选 raw/）。

用法示例：
  .\\.venv\\Scripts\\python.exe deploy/export_data_snapshot.py
  .\\.venv\\Scripts\\python.exe deploy/export_data_snapshot.py --keep-test-users
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SRC_DB = REPO_ROOT / "backend" / "data" / "curriculum.db"
DEFAULT_RAW_DIR = REPO_ROOT / "backend" / "data" / "raw"
DEFAULT_OUT_DIR = REPO_ROOT / "deploy_bundle"


def _normalize_doc_path(raw_path: str) -> str:
    """将 Windows 或本地绝对路径统一转换为容器内可解析的 ../docs/<文件名> 或保留相对路径。"""
    if not raw_path:
        return raw_path
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith("../docs/") or normalized.startswith("data/"):
        return normalized
    filename = normalized.rsplit("/", 1)[-1]
    if filename:
        return f"../docs/{filename}"
    return raw_path


def export_snapshot(
    *,
    src_db: Path,
    raw_dir: Path,
    out_dir: Path,
    remove_users: list[str],
) -> Path:
    if not src_db.is_file():
        raise FileNotFoundError(f"未找到源数据库：{src_db}")

    out_dir.mkdir(parents=True, exist_ok=True)
    snap_db = out_dir / "curriculum.db"
    archive_path = out_dir / "crag-data-snapshot.tar.gz"
    if snap_db.exists():
        snap_db.unlink()

    # 1. WAL 一致性备份（绝不直接修改源库）
    src_conn = sqlite3.connect(f"file:{src_db.as_posix()}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(str(snap_db))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    # 2. 在快照副本上清理临时测试账号与标准化路径
    conn = sqlite3.connect(str(snap_db))
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()
    try:
        removed_summary: list[str] = []
        for uname in remove_users:
            row = cur.execute("SELECT id FROM users WHERE username = ?", (uname,)).fetchone()
            if not row:
                continue
            uid = row[0]
            # 先按 user_id 清理关联业务数据，再删账号
            sess_ids = [
                r[0] for r in cur.execute("SELECT id FROM sessions WHERE user_id = ?", (uid,)).fetchall()
            ]
            if sess_ids:
                ph = ",".join("?" for _ in sess_ids)
                cur.execute(f"DELETE FROM messages WHERE session_id IN ({ph})", sess_ids)
                cur.execute(f"DELETE FROM sessions WHERE id IN ({ph})", sess_ids)
            cur.execute("DELETE FROM student_transcript WHERE user_id = ? OR student_hash = ?", (uid, f"uid_{uid}"))
            cur.execute("DELETE FROM users WHERE id = ?", (uid,))
            removed_summary.append(f"{uname}(id={uid}, sessions={len(sess_ids)})")

        # 标准化 documents.file_path（兼容 Linux 容器路径）
        doc_rows = cur.execute("SELECT id, doc_code, file_path FROM documents").fetchall()
        updated_paths = 0
        for doc_id, _doc_code, fp in doc_rows:
            new_fp = _normalize_doc_path(fp)
            if new_fp != fp:
                cur.execute("UPDATE documents SET file_path = ? WHERE id = ?", (new_fp, doc_id))
                updated_paths += 1

        conn.commit()
        conn.execute("VACUUM")
        integrity = cur.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"快照完整性校验失败：{integrity}")

        # 统计核心语料与账号状态
        docs_cnt = cur.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        docs_online = cur.execute("SELECT COUNT(*) FROM documents WHERE parse_status='online'").fetchone()[0]
        chunks_cnt = cur.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        embedded_cnt = cur.execute("SELECT COUNT(*) FROM chunks WHERE embed_status='done' AND embedding IS NOT NULL").fetchone()[0]
        baselines_cnt = cur.execute("SELECT COUNT(*) FROM curriculum_baseline").fetchone()[0]
        users_left = [r[0] for r in cur.execute("SELECT username FROM users ORDER BY id").fetchall()]
        sample_paths = cur.execute("SELECT doc_code, file_path FROM documents ORDER BY id LIMIT 3").fetchall()
    finally:
        conn.close()

    # 3. 打包为 tar.gz（解压到服务器 /opt/curriculum-rag/data/ 即就绪）
    if archive_path.exists():
        archive_path.unlink()
    with tarfile.open(archive_path, "w:gz") as tf:
        tf.add(snap_db, arcname="curriculum.db")
        if raw_dir.is_dir() and any(raw_dir.iterdir()):
            tf.add(raw_dir, arcname="raw")

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    print(f"[OK] 快照导出成功：{archive_path} ({size_mb:.2f} MB)")
    print(f"     documents={docs_cnt} (online={docs_online}), chunks={chunks_cnt} (embedded={embedded_cnt}), baselines={baselines_cnt}")
    print(f"     已标准化文件路径数：{updated_paths}，示例：{sample_paths}")
    print(f"     已清理测试账号：{removed_summary or '无'}")
    print(f"     快照保留账号：{users_left}")
    print(f"     本地原库未改动：{src_db}")
    return archive_path


def main() -> None:
    parser = argparse.ArgumentParser(description="导出 CurriculumRAG 云服务器部署用干净 SQLite 快照")
    parser.add_argument("--src-db", type=Path, default=DEFAULT_SRC_DB, help="源 SQLite 路径")
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR, help="可选 raw/ 附件目录")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="输出目录")
    parser.add_argument(
        "--remove-users",
        nargs="*",
        default=["test_se23"],
        help="需要从部署快照中清理的测试账号用户名（默认：test_se23）",
    )
    parser.add_argument("--keep-test-users", action="store_true", help="保留全部账号，不清理测试用户")
    args = parser.parse_args()

    remove_list = [] if args.keep_test_users else list(args.remove_users or [])
    export_snapshot(
        src_db=args.src_db,
        raw_dir=args.raw_dir,
        out_dir=args.out_dir,
        remove_users=remove_list,
    )


if __name__ == "__main__":
    main()
