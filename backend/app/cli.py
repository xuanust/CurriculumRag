"""离线命令行工具（`python -m app.cli`）：用于培养方案入库、向量化、库表巡检、表格导出、基线导入与问答调试。

职责：
- 提供 `ingest-plans`、`ingest`、`embed`、`stats`、`export-table`、`import-baselines`、`ask` 子命令；
- 在无 Web 服务情况下直接驱动解析入库、Embedding 与 `ChatPipeline` 端到端验证。

输入/输出：
- 输入：CLI 子命令参数、本地 PDF/DOCX/YAML 文件路径或提问文本；
- 输出：控制台打印的 JSON/文本摘要及进程退出码（0 成功，非 0 失败）。

上下游调用关系：
- 上游：运维脚本、本地开发初始化或排障人员；
- 下游：调用 `DocumentAdminService`、`discover_plans_in_docs`、`ChatPipeline`、`compute_corpus_hash` 及 ORM 模型。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.core.config import REPO_ROOT, get_settings
from app.core.pipeline import ChatPipeline
from app.db.models import Block, Chunk, Course, CurriculumBaseline, Document, ParseIssue
from app.db.session import get_session_factory
from app.modules.admin.service import DocumentAdminService, infer_doc_meta_from_filename
from app.modules.parser.college_splitter import discover_plans_in_docs
from app.modules.retriever.index import compute_corpus_hash
from app.schemas.admin import BaselineInput
from app.schemas.chat import ChatQueryOptions, ChatQueryRequest

import yaml


def _default_plans() -> list[dict]:
    """发现 `docs/` 下待入库培养方案并补全缺失解析规则；无发现时回退至默认 2020/2024 软工方案。"""
    discovered = discover_plans_in_docs(REPO_ROOT / "docs", write_missing_rules=True)
    if discovered:
        return discovered
    return [
        {
            "path": REPO_ROOT / "docs" / "软件学院2020培养方案.pdf",
            "doc_code": "SE-2020-PLAN-v1",
            "title": "软件工程专业培养方案（2020版）",
            "major": "软件工程",
            "grade": 2020,
            "effective_from_ym": "2020-09",
            "is_answerable": 1,
        },
        {
            "path": REPO_ROOT / "docs" / "软件学院2024培养方案.pdf",
            "doc_code": "SE-2024-PLAN-v1",
            "title": "软件工程专业培养方案（2024版）",
            "major": "软件工程",
            "grade": 2024,
            "effective_from_ym": "2024-09",
            "is_answerable": 1,
        },
    ]


def cmd_ingest_plans(no_embed: bool) -> int:
    """批量注册并同步解析默认培养方案列表，按需执行向量化。"""
    admin = DocumentAdminService()
    factory = get_session_factory()
    db = factory()
    try:
        for spec in _default_plans():
            p: Path = spec["path"]
            if not p.exists():
                print(f"[SKIP] Missing file: {p}")
                continue
            doc = admin.register_local_document(
                db,
                file_path=p,
                doc_code=spec["doc_code"],
                title=spec["title"],
                major=spec["major"],
                grade=spec["grade"],
                effective_from_ym=spec["effective_from_ym"],
                is_answerable=spec["is_answerable"],
            )
            stats = admin.parse_and_persist_sync(db, doc)
            print(f"[PARSED] {doc.doc_code}: {json.dumps(stats, ensure_ascii=False)}")
        if not no_embed:
            res = asyncio.run(admin.embed_pending_chunks(db))
            print(f"[EMBED] {json.dumps(res, ensure_ascii=False)}")
        return 0
    finally:
        db.close()


def cmd_ingest(file_path: str, major: str | None, grade: int | None, doc_code: str | None, effective_ym: str | None, no_embed: bool) -> int:
    """入库并解析单个 PDF/DOCX 培养方案文件，缺少元信息时尝试从文件名推断。"""
    settings = get_settings()
    admin = DocumentAdminService(settings=settings)
    p = Path(file_path).resolve()
    if not p.exists():
        print(f"File not found: {p}", file=sys.stderr)
        return 1
    inferred = infer_doc_meta_from_filename(p.name, settings.default_major)
    eff_grade = grade or inferred.get("grade")
    if eff_grade is None:
        print("Cannot infer grade; pass --grade", file=sys.stderr)
        return 1
    eff_major = major or inferred.get("major") or settings.default_major
    eff_code = doc_code or inferred.get("doc_code") or f"DOC-{eff_grade}-PLAN-v1"
    eff_ym = effective_ym or f"{eff_grade:04d}-09"

    db = get_session_factory()()
    try:
        doc = admin.register_local_document(
            db,
            file_path=p,
            doc_code=eff_code,
            title=f"{eff_major}专业培养方案（{eff_grade}版）",
            major=eff_major,
            grade=eff_grade,
            effective_from_ym=eff_ym,
        )
        stats = admin.parse_and_persist_sync(db, doc)
        print(f"[PARSED] {doc.doc_code}: {json.dumps(stats, ensure_ascii=False)}")
        if not no_embed:
            res = asyncio.run(admin.embed_pending_chunks(db, doc_ids=[doc.id]))
            print(f"[EMBED] {json.dumps(res, ensure_ascii=False)}")
        return 0
    finally:
        db.close()


def cmd_embed(force: bool) -> int:
    """对待向量化（或 `--force` 下全部）切片调用 Embedding API 并写入 SQLite BLOB。"""
    admin = DocumentAdminService()
    if not admin.embed.available:
        print("Embed API key not configured (EMBED_API_KEY / DASHSCOPE_API_KEY)", file=sys.stderr)
        return 2
    db = get_session_factory()()
    try:
        res = asyncio.run(admin.embed_pending_chunks(db, force=force))
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["failed"] == 0 else 1
    finally:
        db.close()


def cmd_stats() -> int:
    """输出当前语料哈希、各文档切片/向量化/小计/课程/未解决异常统计及基线总数。"""
    db = get_session_factory()()
    try:
        docs = db.query(Document).order_by(Document.grade.asc()).all()
        print(f"corpus_hash={compute_corpus_hash(db)} documents={len(docs)}")
        for d in docs:
            blk_cnt = db.query(Block).filter(Block.document_id == d.id).count()
            chk_cnt = db.query(Chunk).filter(Chunk.document_id == d.id).count()
            emb_cnt = (
                db.query(Chunk)
                .filter(Chunk.document_id == d.id, Chunk.embed_status == "done")
                .count()
            )
            sub_cnt = (
                db.query(Chunk)
                .filter(Chunk.document_id == d.id, Chunk.is_subtotal == 1)
                .count()
            )
            crs_cnt = db.query(Course).filter(Course.document_id == d.id).count()
            iss_cnt = (
                db.query(ParseIssue)
                .filter(ParseIssue.document_id == d.id, ParseIssue.resolved == 0)
                .count()
            )
            print(
                f"  - {d.doc_code} ({d.major} {d.grade}, from={d.effective_from_ym}, status={d.parse_status}): "
                f"blocks={blk_cnt}, chunks={chk_cnt}, embedded={emb_cnt}, subtotals={sub_cnt}, "
                f"courses={crs_cnt}, open_issues={iss_cnt}"
            )
        bl_cnt = db.query(CurriculumBaseline).count()
        print(f"baselines={bl_cnt}")
        return 0
    finally:
        db.close()


def cmd_export_table(doc_code: str, block_id: int | None) -> int:
    """按文档编码导出结构化表格块 JSON，供人工核对解析结果。"""
    db = get_session_factory()()
    try:
        q = db.query(Block).join(Document, Block.document_id == Document.id).filter(
            Document.doc_code == doc_code, Block.block_type == "table"
        )
        if block_id is not None:
            q = q.filter(Block.id == block_id)
        for b in q.order_by(Block.order_index.asc()).all():
            print(f"=== block_id={b.id} heading={b.heading} page={b.page_start}-{b.page_end} ===")
            print(b.structured_json)
        return 0
    finally:
        db.close()


def cmd_import_baselines(file_path: str) -> int:
    """从 YAML/JSON 文件批量导入培养方案模块学分基线。"""
    p = Path(file_path).resolve()
    raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    entries = raw.get("items", raw) if isinstance(raw, dict) else raw
    items = [BaselineInput(**e) for e in entries]
    db = get_session_factory()()
    try:
        res = DocumentAdminService().import_baselines(db, items)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    finally:
        db.close()


def cmd_ask(question: str, major: str, grade: int | None, enrollment_ym: str | None) -> int:
    """在命令行下以 debug 模式执行一次 `ChatPipeline.run_stream` 并逐条打印 SSE 事件。"""
    db = get_session_factory()()
    try:
        pipe = ChatPipeline()
        req = ChatQueryRequest(
            question=question,
            major=major,
            grade=grade,
            enrollment_ym=enrollment_ym,
            options=ChatQueryOptions(debug=True),
        )

        async def _run() -> None:
            async for ev in pipe.run_stream(db, req):
                print(ev.strip())

        asyncio.run(_run())
        return 0
    finally:
        db.close()


def main() -> int:
    """解析 CLI 子命令与参数并分派至对应处理函数。"""
    parser = argparse.ArgumentParser(description="CurriculumRAG v2 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ip = sub.add_parser("ingest-plans", help="Ingest 2020 & 2024 SE plans from docs/")
    p_ip.add_argument("--no-embed", action="store_true")

    p_in = sub.add_parser("ingest", help="Ingest a single PDF/DOCX file")
    p_in.add_argument("file")
    p_in.add_argument("--major", default=None)
    p_in.add_argument("--grade", type=int, default=None)
    p_in.add_argument("--doc-code", default=None)
    p_in.add_argument("--effective-ym", default=None)
    p_in.add_argument("--no-embed", action="store_true")

    p_em = sub.add_parser("embed", help="Embed pending chunks into SQLite BLOB")
    p_em.add_argument("--force", action="store_true")

    sub.add_parser("stats", help="Print database and index stats")

    p_ex = sub.add_parser("export-table", help="Export structured table blocks JSON")
    p_ex.add_argument("doc_code")
    p_ex.add_argument("--block-id", type=int, default=None)

    p_bl = sub.add_parser("import-baselines", help="Import baselines from YAML/JSON")
    p_bl.add_argument("file")

    p_ask = sub.add_parser("ask", help="Run a CLI question through ChatPipeline")
    p_ask.add_argument("question")
    p_ask.add_argument("--major", default="软件工程")
    p_ask.add_argument("--grade", type=int, default=None)
    p_ask.add_argument("--enrollment-ym", default=None)

    args = parser.parse_args()
    if args.cmd == "ingest-plans":
        return cmd_ingest_plans(args.no_embed)
    if args.cmd == "ingest":
        return cmd_ingest(
            args.file, args.major, args.grade, args.doc_code, args.effective_ym, args.no_embed
        )
    if args.cmd == "embed":
        return cmd_embed(args.force)
    if args.cmd == "stats":
        return cmd_stats()
    if args.cmd == "export-table":
        return cmd_export_table(args.doc_code, args.block_id)
    if args.cmd == "import-baselines":
        return cmd_import_baselines(args.file)
    if args.cmd == "ask":
        return cmd_ask(args.question, args.major, args.grade, args.enrollment_ym)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
