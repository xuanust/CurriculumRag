"""Public document list and admin endpoints (§5.3.4–5.3.9 + baselines)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormUpload
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import (
    require_admin,
    require_admin_write,
    require_user,
    require_user_or_query_token,
)
from app.core.config import BACKEND_DIR, REPO_ROOT, get_settings
from app.core.errors import AppError
from app.db.models import Block, Chunk, Course, Document, ParseIssue, User
from app.db.session import get_db
from app.schemas.admin import (
    BaselineImportRequest,
    BaselineInput,
    BaselineItem,
    DocumentSummary,
    DocumentUploadResponse,
    IndexRebuildRequest,
    IndexRebuildResponse,
    ParseTriggerResponse,
    TableBlockEditRequest,
    TableBlockEditResponse,
    TaskStatusResponse,
)

public_docs_router = APIRouter(prefix="/api", tags=["documents"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


def _unresolved_count():
    return (
        select(func.count(ParseIssue.id))
        .where(ParseIssue.document_id == Document.id, ParseIssue.resolved == 0)
        .correlate(Document)
        .scalar_subquery()
    )


def _doc_summary(d: Document, unresolved: int) -> DocumentSummary:
    return DocumentSummary(
        id=d.id,
        doc_code=d.doc_code,
        title=d.title,
        major=d.major,
        grade=d.grade,
        effective_from_ym=d.effective_from_ym,
        doc_type=d.doc_type,
        version_tag=d.version_tag,
        effective_year=d.effective_year,
        revision_status=d.revision_status,
        parse_status=d.parse_status,
        parse_version=d.parse_version,
        is_answerable=d.is_answerable,
        page_count=d.page_count,
        char_count=d.char_count,
        uploaded_at=d.uploaded_at,
        parsed_at=d.parsed_at,
        issues_unresolved=unresolved,
    )


@public_docs_router.get(
    "/documents",
    response_model=list[DocumentSummary],
    dependencies=[Depends(require_user)],
)
def list_public_documents(
    major: str | None = None,
    grade: int | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
) -> list[DocumentSummary]:
    q = db.query(Document).filter(Document.revision_status == "final")
    if major:
        q = q.filter(Document.major == major)
    if grade is not None:
        q = q.filter(Document.grade == grade)
    if status:
        q = q.filter(Document.parse_status == status)
    docs = q.add_columns(_unresolved_count()).order_by(Document.grade.asc(), Document.id.asc()).all()
    return [_doc_summary(d, count) for d, count in docs]


def _resolve_doc_file(file_path: str) -> Path | None:
    p = Path(file_path)
    candidates = [p] if p.is_absolute() else [p, BACKEND_DIR / p, REPO_ROOT / p]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


@public_docs_router.get(
    "/documents/{doc_code}/file",
    dependencies=[Depends(require_user_or_query_token)],
)
def get_document_file(
    doc_code: str,
    db: Session = Depends(get_db),
) -> FileResponse:
    """Stream original document file inline for side-by-side PDF #page=N preview."""
    doc = db.query(Document).filter(Document.doc_code == doc_code).first()
    if not doc:
        raise AppError("DOC_NOT_FOUND", f"文档 {doc_code} 不存在", status_code=404)
    resolved = _resolve_doc_file(doc.file_path)
    if resolved is None:
        raise AppError("DOC_FILE_NOT_FOUND", f"文档 {doc_code} 原文件不存在", status_code=404)
    media = "application/pdf" if resolved.suffix.lower() == ".pdf" else "application/octet-stream"
    return FileResponse(resolved, media_type=media, content_disposition_type="inline")


@public_docs_router.get(
    "/chunks/{chunk_id}/context",
    dependencies=[Depends(require_user)],
)
def get_chunk_context(
    chunk_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return cited chunk plus parent block/neighbor rows for EvidenceDrawer."""
    chunk = db.query(Chunk).filter(Chunk.id == chunk_id).first()
    if not chunk:
        raise AppError("CHUNK_NOT_FOUND", f"切片 {chunk_id} 不存在", status_code=404)
    block = db.query(Block).filter(Block.id == chunk.block_id).first()
    doc = db.query(Document).filter(Document.id == chunk.document_id).first()
    if not block or not doc:
        raise AppError("BLOCK_NOT_FOUND", f"切片 {chunk_id} 所属父块不存在", status_code=404)

    chunk_sjson = json.loads(chunk.structured_json) if chunk.structured_json else None
    block_sjson = json.loads(block.structured_json) if block.structured_json else None

    table_ctx: dict[str, Any] | None = None
    if block.block_type == "table" and isinstance(block_sjson, dict) and isinstance(block_sjson.get("table"), dict):
        tbl = block_sjson["table"]
        all_rows = list(tbl.get("rows") or [])
        if len(all_rows) <= 50:
            selected_rows = all_rows
        else:
            target_rno = chunk.row_no
            selected_rows = [
                r
                for r in all_rows
                if r.get("is_subtotal")
                or (
                    target_rno is not None
                    and r.get("row_no") is not None
                    and abs(int(r["row_no"]) - int(target_rno)) <= 6
                )
            ]
            if not selected_rows:
                selected_rows = all_rows[:30]
        table_ctx = {
            "header": tbl.get("header") or [],
            "rows": selected_rows,
            "total_rows": len(all_rows),
            "target_row_no": chunk.row_no,
            "footnotes": tbl.get("footnotes") or [],
        }

    highlight_span: dict[str, int] | None = None
    plain = block.text_plain or ""
    if plain and chunk.text:
        idx = plain.find(chunk.text)
        if idx < 0:
            core = chunk.text.split("\n", 1)[-1].strip()
            if len(core) >= 6:
                idx = plain.find(core)
                if idx >= 0:
                    highlight_span = {"start": idx, "end": idx + len(core)}
        else:
            highlight_span = {"start": idx, "end": idx + len(chunk.text)}

    return {
        "chunk": {
            "chunk_id": chunk.id,
            "chunk_type": chunk.chunk_type,
            "text": chunk.text,
            "structured_json": chunk_sjson,
            "doc_code": chunk.doc_code,
            "doc_title": doc.title,
            "major": chunk.major,
            "grade": chunk.grade,
            "page_no": chunk.page_no,
            "row_no": chunk.row_no,
            "table_no": chunk.table_no,
            "course_code": chunk.course_code,
            "module_code": chunk.module_code,
            "is_subtotal": bool(chunk.is_subtotal),
        },
        "block": {
            "block_id": block.id,
            "block_type": block.block_type,
            "heading": block.heading,
            "path": block.path,
            "page_start": block.page_start,
            "page_end": block.page_end,
            "text_plain": plain,
            "table": table_ctx,
            "highlight_span": highlight_span,
        },
        "has_pdf": doc.file_path.lower().endswith(".pdf"),
    }


@admin_router.get("/documents", response_model=list[DocumentSummary], dependencies=[Depends(require_admin)])
def list_admin_documents(
    major: str | None = None,
    grade: int | None = None,
    db: Session = Depends(get_db),
) -> list[DocumentSummary]:
    q = db.query(Document)
    if major:
        q = q.filter(Document.major == major)
    if grade is not None:
        q = q.filter(Document.grade == grade)
    docs = q.add_columns(_unresolved_count()).order_by(Document.id.desc()).all()
    return [_doc_summary(d, count) for d, count in docs]


@admin_router.post("/documents", response_model=DocumentUploadResponse, dependencies=[Depends(require_admin_write)])
async def upload_document(
    file: UploadFile = File(...),
    major: str | None = Form(default=None),
    grade: int | None = Form(default=None),
    doc_type: str | None = Form(default=None),
    version_tag: str | None = Form(default=None),
    revision_status: str = Form(default="final"),
    effective_year: int | None = Form(default=None),
    effective_from_ym: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    doc_code: str | None = Form(default=None),
    title: str | None = Form(default=None),
    is_answerable: int = Form(default=1),
    force_new: bool = Form(default=False),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> DocumentUploadResponse:
    content = await file.read(get_settings().max_file_mb * 1024 * 1024 + 1)
    res = await run_in_threadpool(
        reg.admin.upload_document,
        db,
        filename=file.filename or "upload.pdf",
        content=content,
        major=major,
        grade=grade,
        doc_type=doc_type,
        version_tag=version_tag,
        revision_status=revision_status,
        effective_year=effective_year,
        effective_from_ym=effective_from_ym,
        source_url=source_url,
        doc_code=doc_code,
        title=title,
        is_answerable=is_answerable,
        force_new=force_new,
    )
    return DocumentUploadResponse(**res)


@admin_router.post("/documents/{doc_id}/parse", response_model=ParseTriggerResponse, dependencies=[Depends(require_admin_write)])
async def trigger_parse(
    doc_id: int,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> ParseTriggerResponse:
    res = await reg.admin.trigger_parse_task(db, doc_id)
    return ParseTriggerResponse(**res)


@admin_router.get("/tasks/{task_id}", response_model=TaskStatusResponse, dependencies=[Depends(require_admin)])
def get_task_status(
    task_id: str,
    reg: ServiceRegistry = Depends(get_registry),
) -> TaskStatusResponse:
    rec = reg.admin.get_task(task_id)
    if not rec:
        raise AppError("TASK_NOT_FOUND", f"任务 {task_id} 不存在", status_code=404)
    return TaskStatusResponse(
        task_id=rec.task_id,
        status=rec.status,  # type: ignore[arg-type]
        progress=rec.progress,
        result=rec.result,
        error=rec.error,
    )


@admin_router.get("/documents/{doc_id}", dependencies=[Depends(require_admin)])
def get_document_detail(
    doc_id: int,
    view: str = Query(default="blocks"),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
    type: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise AppError("DOC_NOT_FOUND", f"文档 {doc_id} 不存在", status_code=404)

    q = db.query(Block).filter(Block.document_id == doc_id)
    if type:
        q = q.filter(Block.block_type == type)
    total = q.count()
    items_orm = (
        q.order_by(Block.order_index.asc())
        .offset((page - 1) * size)
        .limit(size)
        .all()
    )
    items = []
    for b in items_orm:
        sjson = json.loads(b.structured_json) if b.structured_json else None
        rows_cnt = len((sjson or {}).get("table", {}).get("rows", [])) if sjson else 0
        block_issues = (
            db.query(ParseIssue)
            .filter(ParseIssue.block_id == b.id, ParseIssue.resolved == 0)
            .order_by(ParseIssue.id.asc())
            .all()
        )
        items.append(
            {
                "block_id": b.id,
                "block_type": b.block_type,
                "heading": b.heading,
                "path": b.path,
                "page_start": b.page_start,
                "page_end": b.page_end,
                "rows": rows_cnt,
                "issues": len(block_issues),
                "issues_list": [
                    {
                        "issue_id": iss.id,
                        "page_no": iss.page_no,
                        "table_no": iss.table_no,
                        "issue_type": iss.issue_type,
                        "severity": iss.severity,
                        "raw_snippet": iss.raw_snippet,
                        "detail": iss.detail,
                    }
                    for iss in block_issues
                ],
                "text_preview": b.text_plain[:160],
                "text_plain": b.text_plain,
                "structured_json": sjson if view == "full" or b.block_type == "table" else None,
            }
        )
    return {
        "doc_id": doc.id,
        "doc_code": doc.doc_code,
        "title": doc.title,
        "major": doc.major,
        "grade": doc.grade,
        "effective_from_ym": doc.effective_from_ym,
        "page_count": doc.page_count,
        "parse_version": doc.parse_version,
        "has_pdf": doc.file_path.lower().endswith(".pdf"),
        "parse_status": doc.parse_status,
        "total": total,
        "page": page,
        "size": size,
        "items": items,
    }


@admin_router.put("/blocks/{block_id}/table", response_model=TableBlockEditResponse, dependencies=[Depends(require_admin_write)])
async def update_table_block(
    block_id: int,
    payload: TableBlockEditRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> TableBlockEditResponse:
    res = await reg.admin.update_table_block(db, block_id, payload)
    return TableBlockEditResponse(**res)


@admin_router.get("/parse-failures", dependencies=[Depends(require_admin)])
def list_parse_failures(
    resolved: bool = Query(default=False),
    doc_id: int | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    q = (
        db.query(ParseIssue, Document.doc_code)
        .join(Document, ParseIssue.document_id == Document.id)
        .filter(ParseIssue.resolved == (1 if resolved else 0))
    )
    if doc_id is not None:
        q = q.filter(ParseIssue.document_id == doc_id)
    rows = q.order_by(ParseIssue.id.desc()).all()
    items = [
        {
            "issue_id": iss.id,
            "document_id": iss.document_id,
            "block_id": iss.block_id,
            "doc_code": dcode,
            "page_no": iss.page_no,
            "table_no": iss.table_no,
            "issue_type": iss.issue_type,
            "severity": iss.severity,
            "raw_snippet": iss.raw_snippet,
            "detail": iss.detail,
            "resolved": bool(iss.resolved),
        }
        for iss, dcode in rows
    ]
    return {"total": len(items), "items": items}


@admin_router.get("/index/status", dependencies=[Depends(require_admin)])
def get_index_status(
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, Any]:
    """Return index partition statistics, model metadata, and BM25 cache coverage."""
    settings = get_settings()
    stats = reg.index_manager.get_stats(db)
    data_dir = settings.data_path

    # Aggregate chunk status per (major, grade)
    chunk_rows = (
        db.query(
            Chunk.major,
            Chunk.grade,
            Chunk.embed_status,
            func.count(Chunk.id),
        )
        .group_by(Chunk.major, Chunk.grade, Chunk.embed_status)
        .all()
    )
    part_map: dict[tuple[str, int], dict[str, Any]] = {}
    for m, g, st, cnt in chunk_rows:
        entry = part_map.setdefault(
            (m, int(g)),
            {
                "major": m,
                "grade": int(g),
                "doc_codes": [],
                "chunks_total": 0,
                "chunks_embedded": 0,
                "chunks_pending": 0,
                "chunks_failed": 0,
                "courses_count": 0,
                "bm25_cached": False,
            },
        )
        c_int = int(cnt)
        entry["chunks_total"] += c_int
        if st == "done":
            entry["chunks_embedded"] += c_int
        elif st == "failed":
            entry["chunks_failed"] += c_int
        else:
            entry["chunks_pending"] += c_int

    for d in db.query(Document).order_by(Document.grade.asc(), Document.id.asc()).all():
        entry = part_map.setdefault(
            (d.major, int(d.grade)),
            {
                "major": d.major,
                "grade": int(d.grade),
                "doc_codes": [],
                "chunks_total": 0,
                "chunks_embedded": 0,
                "chunks_pending": 0,
                "chunks_failed": 0,
                "courses_count": 0,
                "bm25_cached": False,
            },
        )
        if d.doc_code not in entry["doc_codes"]:
            entry["doc_codes"].append(d.doc_code)

    course_counts = (
        db.query(Course.major, Course.grade, func.count(Course.id))
        .group_by(Course.major, Course.grade)
        .all()
    )
    for m, g, cnt in course_counts:
        if (m, int(g)) in part_map:
            part_map[(m, int(g))]["courses_count"] = int(cnt)

    bm25_files = list(data_dir.glob("bm25_*.pkl")) if data_dir.exists() else []
    for (m, g), entry in part_map.items():
        prefix_true = f"bm25_{m}_{g}_1_"
        prefix_false = f"bm25_{m}_{g}_0_"
        entry["bm25_cached"] = any(
            f.name.startswith(prefix_true) or f.name.startswith(prefix_false)
            for f in bm25_files
        )

    partitions = sorted(part_map.values(), key=lambda x: (x["major"], x["grade"]))
    return {
        "corpus_hash": stats["corpus_hash"],
        "cached_partitions": stats["cached_partitions"],
        "chunks_total": stats["chunks_total"],
        "chunks_embedded": stats["chunks_embedded"],
        "embed_model": settings.embed_model,
        "embed_dim": settings.embed_dim,
        "rerank_model": settings.rerank_model,
        "gen_model": settings.gen_model,
        "partitions": partitions,
    }


@admin_router.post("/index/rebuild", response_model=IndexRebuildResponse, dependencies=[Depends(require_admin_write)])
async def rebuild_index(
    req: IndexRebuildRequest,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> IndexRebuildResponse:
    res = await reg.admin.trigger_rebuild_task(
        db, doc_codes=req.doc_codes, force=req.force
    )
    return IndexRebuildResponse(**res)


@admin_router.get("/baselines", response_model=list[BaselineItem], dependencies=[Depends(require_admin)])
def list_baselines(
    major: str | None = None,
    grade: int | None = None,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> list[BaselineItem]:
    rows = reg.admin.list_baselines(db, major=major, grade=grade)
    return [
        BaselineItem(
            id=b.id,
            major=b.major,
            grade=b.grade,
            module_code=b.module_code,
            module_name=b.module_name,
            required_credit=b.required_credit,
            source_doc_code=b.source_doc_code,
            source_page=b.source_page,
            source_row_no=b.source_row_no,
            evidence_text=b.evidence_text,
            status=b.status,  # type: ignore[arg-type]
            confirmed_by=b.confirmed_by,
            confirmed_at=b.confirmed_at,
            note=b.note,
            created_at=b.created_at,
            updated_at=b.updated_at,
        )
        for b in rows
    ]


@admin_router.put("/baselines", response_model=BaselineItem)
def upsert_baseline(
    item: BaselineInput,
    operator: User = Depends(require_admin_write),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> BaselineItem:
    if item.status == "confirmed" and not item.confirmed_by:
        item.confirmed_by = operator.username
    b = reg.admin.upsert_baseline(db, item)
    return BaselineItem(
        id=b.id,
        major=b.major,
        grade=b.grade,
        module_code=b.module_code,
        module_name=b.module_name,
        required_credit=b.required_credit,
        source_doc_code=b.source_doc_code,
        source_page=b.source_page,
        source_row_no=b.source_row_no,
        evidence_text=b.evidence_text,
        status=b.status,  # type: ignore[arg-type]
        confirmed_by=b.confirmed_by,
        confirmed_at=b.confirmed_at,
        note=b.note,
        created_at=b.created_at,
        updated_at=b.updated_at,
    )


@admin_router.delete("/baselines/{baseline_id}", dependencies=[Depends(require_admin_write)])
def delete_baseline(
    baseline_id: int,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, Any]:
    reg.admin.delete_baseline(db, baseline_id)
    return {"deleted": baseline_id}


@admin_router.post("/baselines/import", dependencies=[Depends(require_admin_write)])
async def import_baselines(
    request: Request,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, int]:
    try:
        if "multipart/form-data" in request.headers.get("content-type", "").lower():
            async with request.form(max_files=1) as form:
                file = form.get("file")
                if not isinstance(file, FormUpload):
                    raise AppError("EMPTY_BASELINE_IMPORT", "请上传基线文件", 422)
                raw = await file.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise AppError("FILE_TOO_LARGE", "基线文件不能超过 1 MB", 413)
                parsed = await run_in_threadpool(yaml.safe_load, raw.decode("utf-8-sig"))
        else:
            parsed = await request.json()
        if isinstance(parsed, list):
            parsed = {"items": parsed}
        items = BaselineImportRequest.model_validate(parsed).items
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise AppError("INVALID_BASELINE_IMPORT", "基线格式或字段错误", 422) from exc
    if not items:
        raise AppError("EMPTY_BASELINE_IMPORT", "请提供至少一条基线", 422)
    return await run_in_threadpool(reg.admin.import_baselines, db, items)
