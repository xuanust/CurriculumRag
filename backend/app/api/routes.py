"""API 路由：health / chat / sessions / documents / admin ingest。"""
from __future__ import annotations

import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.core.config import get_settings
from app.core.ingest import ingest_file
from app.core.pipeline import QAPipeline
from app.db.models import Document, get_session
from app.schemas.chat import ChatQueryRequest

router = APIRouter(prefix="/api")


def _db():
    s = get_session()
    try:
        yield s
    finally:
        s.close()


@router.get("/health")
def health():
    s = get_session()
    try:
        docs = s.query(Document).count()
        status = "ok" if docs > 0 else "ok_no_data"
    finally:
        s.close()
    return {"status": status, "app": get_settings().app_name, "documents": docs}


@router.post("/chat")
def chat(req: ChatQueryRequest, s=Depends(_db)):
    import uuid

    pipeline = QAPipeline(s)
    session_key = req.session_key or uuid.uuid4().hex
    result = pipeline.answer(req.question, session_key, req.grade)
    return {
        "status": result.status,
        "text": result.text,
        "citations": result.citations,
        "refusal_code": result.refusal_code,
        "intent": result.intent,
        "grade": result.grade,
        "degraded": result.degraded,
        "session_key": session_key,
    }


@router.post("/sessions")
def create_session(grade: int | None = None, s=Depends(_db)):
    from app.modules.session.manager import create_session as mk

    sess = mk(s, grade)
    return {"session_key": sess.session_key, "grade": sess.grade}


@router.get("/documents")
def list_documents(s=Depends(_db)):
    docs = s.query(Document).all()
    return [
        {
            "id": d.id, "doc_code": d.doc_code, "title": d.title,
            "major": d.major, "grade": d.grade, "doc_type": d.doc_type,
            "parse_status": d.parse_status, "page_count": d.page_count,
        }
        for d in docs
    ]


@router.post("/admin/ingest")
def admin_ingest(
    file: UploadFile = File(...),
    doc_code: str = Form(...),
    title: str = Form(...),
    major: str = Form("软件工程"),
    grade: int = Form(...),
    doc_type: str = Form("plan"),
    admin_token: str = Form(...),
    s=Depends(_db),
):
    settings = get_settings()
    if admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail="invalid admin_token")

    data_dir = Path(settings.data_dir) / "raw"
    data_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "").suffix or ".pdf"
    dest = data_dir / f"{doc_code}{ext}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    try:
        doc_id = ingest_file(s, str(dest), doc_code, title, major, grade, doc_type)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"解析失败: {e}")
    return {"document_id": doc_id, "doc_code": doc_code, "status": "parsed"}


@router.post("/credit/analyze")
def credit_analyze(
    file: UploadFile = File(...),
    grade: int | None = None,
    s=Depends(_db),
):
    """上传成绩文件（CSV/Excel），返回按模块归集的学分汇总。"""
    from app.modules.credit.analyzer import CreditAnalyzer

    content = file.file.read()
    analyzer = CreditAnalyzer(s)
    try:
        result = analyzer.analyze(content, file.filename or "", grade)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"成绩文件解析失败: {e}")
    return result
