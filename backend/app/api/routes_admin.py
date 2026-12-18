"""Public document list and admin endpoints (§5.3.4–5.3.9 + baselines)."""
from __future__ import annotations

import json
from typing import Any

import yaml
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from sqlalchemy.orm import Session

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_admin, require_admin_write
from app.core.errors import AppError
from app.db.models import Block, Document, ParseIssue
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


def _doc_summary(db: Session, d: Document) -> DocumentSummary:
    unresolved = (
        db.query(ParseIssue)
        .filter(ParseIssue.document_id == d.id, ParseIssue.resolved == 0)
        .count()
    )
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


@public_docs_router.get("/documents", response_model=list[DocumentSummary])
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
    docs = q.order_by(Document.grade.asc(), Document.id.asc()).all()
    return [_doc_summary(db, d) for d in docs]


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
    docs = q.order_by(Document.id.desc()).all()
    return [_doc_summary(db, d) for d in docs]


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
    content = await file.read()
    res = reg.admin.upload_document(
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
        iss_cnt = (
            db.query(ParseIssue)
            .filter(ParseIssue.block_id == b.id, ParseIssue.resolved == 0)
            .count()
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
                "issues": iss_cnt,
                "text_preview": b.text_plain[:160],
                "structured_json": sjson if view == "full" or b.block_type == "table" else None,
            }
        )
    return {
        "doc_id": doc.id,
        "doc_code": doc.doc_code,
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


@admin_router.put("/baselines", response_model=BaselineItem, dependencies=[Depends(require_admin_write)])
def upsert_baseline(
    item: BaselineInput,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> BaselineItem:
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
    file: UploadFile | None = File(default=None),
    body: BaselineImportRequest | None = None,
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, int]:
    items: list[BaselineInput] = []
    if file is not None:
        raw = (await file.read()).decode("utf-8")
        parsed = yaml.safe_load(raw)
        raw_list = parsed.get("items", parsed) if isinstance(parsed, dict) else parsed
        if not isinstance(raw_list, list):
            raise AppError("INVALID_BASELINE_IMPORT", "基线导入文件格式错误", status_code=422)
        items = [BaselineInput(**entry) for entry in raw_list]
    elif body is not None:
        items = body.items
    else:
        raise AppError("EMPTY_BASELINE_IMPORT", "请提供 YAML/JSON 文件或 items 列表", status_code=422)
    return reg.admin.import_baselines(db, items)
