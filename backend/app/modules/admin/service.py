"""文档管理后台服务：上传登记去重、串行加锁解析/重建、在线表格编辑（增量重切重嵌）与基线 CRUD（§4.1）。

输入：上传文件字节流、本地路径、表格编辑请求体 `TableBlockEditRequest` 及基线 `BaselineInput`。
输出：文档登记状态、异步任务句柄 `TaskRecord`、解析/嵌入统计与 `CurriculumBaseline` 记录。
上下游：由管理端 API 与 CLI `ingest` 调用；依赖 `Parser`、`Chunker`、`EmbedProvider`、`IndexManager` 及多张知识库 ORM 表。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings, now_iso
from app.core.errors import AppError
from app.core.logging import get_logger
from app.db.models import (
    AuditLog,
    Block,
    Chunk,
    Course,
    CourseAlias,
    CurriculumBaseline,
    Document,
    Module,
    ParseIssue,
)
from app.db.session import get_session_factory
from app.modules.chunker.chunker import Chunker
from app.modules.normalizer.normalizer import generate_aliases_for_course
from app.modules.parser.parser import BlockDraft, Parser, extract_courses_from_blocks
from app.modules.retriever.index import IndexManager, compute_corpus_hash, get_index_manager
from app.providers.base import ProviderError
from app.providers.embed import EmbedProvider
from app.schemas.admin import BaselineInput, TableBlockEditRequest

logger = get_logger(__name__)

_STD_FILENAME_RE = re.compile(
    r"^(?P<major>[A-Za-z]+)-(?P<grade>20\d{2})-(?P<dtype>[A-Za-z]+)-(?P<ver>v\d+)"
)
_LEGACY_FILENAME_RE = re.compile(
    r"^(?P<major>[A-Za-z]+)-(?P<dtype>[A-Za-z]+)-(?P<grade>20\d{2})"
)
from app.modules.parser.college_splitter import MAJOR_CODE_MAP

_MAJOR_CODE_MAP = {code: major for major, code in MAJOR_CODE_MAP.items()}


@dataclass
class TaskRecord:
    task_id: str
    status: str = "running"  # running | succeeded | failed
    progress: float = 0.0
    result: dict[str, Any] | None = None
    error: str | None = None


def infer_doc_meta_from_filename(
    filename: str, default_major: str
) -> dict[str, Any]:
    """从标准命名（`MAJOR-GRADE-TYPE-vN`）或旧命名（`MAJOR-TYPE-GRADE`）文件名推断文档元数据。"""
    stem = Path(filename).stem
    m = _STD_FILENAME_RE.match(stem)
    if m:
        mcode = m.group("major").upper()
        grade = int(m.group("grade"))
        dtype = m.group("dtype").lower()
        ver = m.group("ver")
        return {
            "doc_code": f"{mcode}-{grade}-{dtype.upper()}-{ver}",
            "major": _MAJOR_CODE_MAP.get(mcode, default_major),
            "grade": grade,
            "doc_type": dtype if dtype in ("plan", "syllabus", "baseline", "transcript") else "plan",
            "version_tag": ver,
        }
    m2 = _LEGACY_FILENAME_RE.match(stem)
    if m2:
        mcode = m2.group("major").upper()
        grade = int(m2.group("grade"))
        dtype = m2.group("dtype").lower()
        return {
            "doc_code": f"{mcode}-{grade}-{dtype.upper()}-v1",
            "major": _MAJOR_CODE_MAP.get(mcode, default_major),
            "grade": grade,
            "doc_type": dtype if dtype in ("plan", "syllabus", "baseline", "transcript") else "plan",
            "version_tag": "v1",
        }
    return {}


class DocumentAdminService:
    """管理培养方案文档全生命周期，通过 `asyncio.Lock` 串行保护解析与索引重建任务。"""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        embed_provider: EmbedProvider | None = None,
        index_manager: IndexManager | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.embed = embed_provider or EmbedProvider(self.settings)
        self.index_manager = index_manager or get_index_manager()
        self.parser = Parser()
        self.chunker = Chunker()
        # 串行互斥锁：防止并发解析或全量重建造成 SQLite 写冲突与索引状态撕裂
        self._op_lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None
        self._tasks: dict[str, TaskRecord] = {}

    def get_task(self, task_id: str) -> TaskRecord | None:
        """按任务 ID 查询内存中的异步解析/重建任务进度与结果。"""
        return self._tasks.get(task_id)

    def upload_document(
        self,
        db: Session,
        *,
        filename: str,
        content: bytes,
        major: str | None = None,
        grade: int | None = None,
        doc_type: str | None = None,
        version_tag: str | None = None,
        revision_status: str = "final",
        effective_year: int | None = None,
        effective_from_ym: str | None = None,
        source_url: str | None = None,
        doc_code: str | None = None,
        title: str | None = None,
        is_answerable: int = 1,
        force_new: bool = False,
    ) -> dict[str, Any]:
        """校验格式/大小并基于文件 SHA-256 幂等去重后登记上传文档至 `data/raw`。"""
        ext = Path(filename).suffix.lower()
        if ext not in (".pdf", ".docx"):
            raise AppError(
                code="UNSUPPORTED_DOC_FORMAT",
                message=f"仅支持 .pdf 或 .docx 文档，不支持 {ext}",
                status_code=422,
            )
        max_bytes = self.settings.max_file_mb * 1024 * 1024
        if len(content) > max_bytes:
            raise AppError(
                code="FILE_TOO_LARGE",
                message=f"文件大小超过 {self.settings.max_file_mb} MB 上限",
                status_code=400,
            )

        sha256 = hashlib.sha256(content).hexdigest()
        existing = db.query(Document).filter(Document.file_sha256 == sha256).first()
        if existing and not force_new:
            return {
                "doc_id": existing.id,
                "doc_code": existing.doc_code,
                "parse_status": existing.parse_status,
                "duplicate_of": existing.doc_code,
                "message": f"同一文件已入库（doc_code={existing.doc_code}），跳过重复登记",
            }

        inferred = infer_doc_meta_from_filename(filename, self.settings.default_major)
        eff_major = major or inferred.get("major") or self.settings.default_major
        eff_grade = grade or inferred.get("grade")
        if eff_grade is None:
            raise AppError(
                code="MISSING_GRADE",
                message="无法从文件名推断年级，请在表单中填写 grade",
                status_code=422,
            )
        eff_dtype = doc_type or inferred.get("doc_type") or "plan"
        eff_ver = version_tag or inferred.get("version_tag") or "v1"
        eff_code = doc_code or inferred.get("doc_code") or f"DOC-{eff_grade}-{eff_dtype.upper()}-{eff_ver}"
        if not content:
            raise AppError("EMPTY_DOCUMENT", "文档内容为空", 422)
        if not re.fullmatch(r"[\w-][\w.-]{0,119}", eff_code) or eff_code.endswith("."):
            raise AppError("INVALID_DOC_CODE", "文档编号只能使用文字、数字、下划线、点和连字符", 422)
        if eff_dtype not in {"plan", "syllabus", "baseline", "transcript"} or revision_status not in {
            "draft", "final", "superseded"
        }:
            raise AppError("INVALID_DOCUMENT", "文档类型或修订状态不正确", 422)
        if is_answerable not in (0, 1) or not 1000 <= eff_grade <= 9999:
            raise AppError("INVALID_DOCUMENT", "文档年份或问答开关不正确", 422)
        if db.query(Document).filter(Document.doc_code == eff_code).first():
            eff_code = f"{eff_code}-{uuid.uuid4().hex[:12]}"

        eff_ym = effective_from_ym or f"{eff_grade:04d}-09"
        if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", eff_ym):
            raise AppError("INVALID_DOCUMENT", "生效年月应为 YYYY-MM", 422)
        raw_dir = self.settings.data_path / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        dest = raw_dir / f"{uuid.uuid4().hex}{ext}"
        with dest.open("xb") as output:
            output.write(content)

        doc = Document(
            doc_code=eff_code,
            title=title or f"{eff_major}专业培养方案（{eff_grade}版）",
            major=eff_major,
            grade=eff_grade,
            effective_from_ym=eff_ym,
            doc_type=eff_dtype,
            version_tag=eff_ver,
            effective_year=effective_year or eff_grade,
            revision_status=revision_status,
            source_url=source_url,
            file_path=str(dest),
            file_sha256=sha256,
            parse_status="uploaded",
            parse_version=0,
            is_answerable=is_answerable,
            uploaded_at=now_iso(),
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        return {
            "doc_id": doc.id,
            "doc_code": doc.doc_code,
            "parse_status": doc.parse_status,
            "duplicate_of": None,
            "message": "已登记，可触发解析",
        }

    def register_local_document(
        self,
        db: Session,
        *,
        file_path: Path,
        doc_code: str,
        title: str,
        major: str,
        grade: int,
        effective_from_ym: str,
        doc_type: str = "plan",
        is_answerable: int = 1,
    ) -> Document:
        """幂等登记本地文档（供 CLI `ingest` / `ingest-plans` 批处理调用）。"""
        sha256 = hashlib.sha256(file_path.read_bytes()).hexdigest()
        existing = db.query(Document).filter(Document.doc_code == doc_code).first()
        if existing:
            existing.file_path = str(file_path)
            existing.file_sha256 = sha256
            existing.major = major
            existing.grade = grade
            existing.effective_from_ym = effective_from_ym
            existing.is_answerable = is_answerable
            db.commit()
            return existing

        doc = Document(
            doc_code=doc_code,
            title=title,
            major=major,
            grade=grade,
            effective_from_ym=effective_from_ym,
            doc_type=doc_type,
            version_tag="v1",
            effective_year=grade,
            revision_status="final",
            file_path=str(file_path),
            file_sha256=sha256,
            parse_status="uploaded",
            parse_version=0,
            is_answerable=is_answerable,
            uploaded_at=now_iso(),
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        return doc

    def parse_and_persist_sync(
        self, db: Session, doc: Document
    ) -> dict[str, Any]:
        """同步解析文档并原子落库：抽取块/切片/课程/别名/模块，清空重建前按 `chunk_hash` 复用旧向量。"""
        doc.parse_status = "parsing"
        db.commit()

        try:
            res = self.parser.parse_document(doc.file_path, doc.doc_code)
            courses, course_conflicts = extract_courses_from_blocks(
                res.blocks, doc.major, doc.grade
            )
            all_issues = list(res.issues) + list(course_conflicts)

            # 清空旧切片前先按 chunk_hash 缓存已完成向量，重解析时未变动文本免重复嵌入
            old_emb: dict[str, tuple[bytes, int | None, str | None]] = {}
            for ch in db.query(Chunk).filter(Chunk.document_id == doc.id).all():
                if ch.embedding is not None and ch.embed_status == "done":
                    old_emb[ch.chunk_hash] = (
                        ch.embedding,
                        ch.embedding_dim,
                        ch.embedding_model,
                    )

            # 可重入清理文档派生表，确保单事务内全量刷新
            db.query(ParseIssue).filter(ParseIssue.document_id == doc.id).delete()
            db.query(Chunk).filter(Chunk.document_id == doc.id).delete()
            db.query(Block).filter(Block.document_id == doc.id).delete()
            db.query(Course).filter(Course.document_id == doc.id).delete()
            db.flush()

            order_to_block: dict[int, Block] = {}
            for b in res.blocks:
                blk = Block(
                    document_id=doc.id,
                    block_type=b.block_type,
                    block_no=b.block_no,
                    heading=b.heading,
                    path=b.path,
                    depth=b.depth,
                    page_start=b.page_start,
                    page_end=b.page_end,
                    order_index=b.order_index,
                    text_plain=b.text_plain,
                    structured_json=json.dumps(b.structured_json, ensure_ascii=False)
                    if b.structured_json is not None
                    else None,
                    char_start=b.char_start,
                    char_end=b.char_end,
                )
                db.add(blk)
                order_to_block[b.order_index] = blk
            db.flush()

            chunk_drafts = self.chunker.chunk_document(
                res.blocks, major=doc.major, grade=doc.grade, doc_code=doc.doc_code
            )
            ts = now_iso()
            key_to_chunk: dict[tuple[int, str], Chunk] = {}
            reused_cnt = 0

            for cd in chunk_drafts:
                blk = order_to_block.get(cd.block_order_index)
                if blk is None:
                    continue
                cached = old_emb.get(cd.chunk_hash)
                if cached is not None:
                    reused_cnt += 1
                ch = Chunk(
                    block_id=blk.id,
                    document_id=doc.id,
                    chunk_type=cd.chunk_type,
                    seq_in_block=cd.seq_in_block,
                    text=cd.text,
                    structured_json=json.dumps(cd.structured_json, ensure_ascii=False)
                    if cd.structured_json is not None
                    else None,
                    major=cd.major,
                    grade=cd.grade,
                    doc_code=cd.doc_code,
                    page_no=cd.page_no,
                    row_no=cd.row_no,
                    table_no=cd.table_no,
                    course_code=cd.course_code,
                    module_code=cd.module_code,
                    token_len=cd.token_len,
                    has_inherited=cd.has_inherited,
                    is_subtotal=cd.is_subtotal,
                    embed_status="done" if cached else "pending",
                    embedding=cached[0] if cached else None,
                    embedding_dim=cached[1] if cached else None,
                    embedding_model=cached[2] if cached else None,
                    chunk_hash=cd.chunk_hash,
                    created_at=ts,
                    updated_at=ts,
                )
                db.add(ch)
                if cd.course_code:
                    key_to_chunk[(cd.block_order_index, cd.course_code)] = ch
            db.flush()

            # Persist modules & courses + auto-aliases
            seen_mods: set[str] = set()
            for c_dict in courses:
                mod = c_dict.get("module_code")
                if mod and mod not in seen_mods:
                    seen_mods.add(mod)
                    exists_mod = (
                        db.query(Module)
                        .filter(
                            Module.module_code == mod,
                            Module.major == doc.major,
                            Module.grade == doc.grade,
                        )
                        .first()
                    )
                    if not exists_mod:
                        db.add(
                            Module(
                                module_code=mod,
                                module_name=mod,
                                major=doc.major,
                                grade=doc.grade,
                            )
                        )

                src_chunk = key_to_chunk.get(
                    (c_dict["block_order_index"], c_dict["course_code"])
                )
                # Upsert per (course_code, major, grade)
                existing_c = (
                    db.query(Course)
                    .filter(
                        Course.course_code == c_dict["course_code"],
                        Course.major == doc.major,
                        Course.grade == doc.grade,
                    )
                    .first()
                )
                if existing_c:
                    c_obj = existing_c
                    c_obj.course_name_std = c_dict["course_name_std"]
                    c_obj.credit = c_dict["credit"]
                    c_obj.module_code = c_dict["module_code"]
                    c_obj.document_id = doc.id
                    c_obj.source_chunk_id = src_chunk.id if src_chunk else None
                else:
                    c_obj = Course(
                        course_code=c_dict["course_code"],
                        course_name_std=c_dict["course_name_std"],
                        credit=c_dict["credit"],
                        hours_lecture=c_dict["hours_lecture"],
                        hours_lab=c_dict["hours_lab"],
                        course_type=c_dict["course_type"],
                        module_code=c_dict["module_code"],
                        open_semester=c_dict["open_semester"],
                        prerequisites=c_dict["prerequisites"],
                        major=doc.major,
                        grade=doc.grade,
                        document_id=doc.id,
                        source_chunk_id=src_chunk.id if src_chunk else None,
                    )
                    db.add(c_obj)
                    db.flush()

                for al, atype in generate_aliases_for_course(c_dict["course_name_std"]):
                    exists_al = (
                        db.query(CourseAlias)
                        .filter(
                            CourseAlias.course_id == c_obj.id,
                            CourseAlias.alias == al,
                        )
                        .first()
                    )
                    if not exists_al:
                        db.add(
                            CourseAlias(
                                course_id=c_obj.id,
                                alias=al,
                                alias_type=atype,
                                source="plan",
                                confidence=0.9,
                                created_at=ts,
                            )
                        )

            for iss in all_issues:
                blk = (
                    order_to_block.get(iss.block_order_index)
                    if iss.block_order_index is not None
                    else None
                )
                db.add(
                    ParseIssue(
                        document_id=doc.id,
                        block_id=blk.id if blk else None,
                        page_no=iss.page_no,
                        table_no=iss.table_no,
                        issue_type=iss.issue_type,
                        severity=iss.severity,
                        raw_snippet=iss.raw_snippet,
                        detail=iss.detail,
                        created_at=ts,
                    )
                )

            high_count = sum(1 for i in all_issues if i.severity == "high")
            doc.page_count = res.page_count
            doc.char_count = res.char_count
            doc.parse_version += 1
            doc.parsed_at = ts
            doc.parser_profile = doc.doc_code
            doc.parse_status = "needs_fix" if high_count > 0 else "online"
            db.commit()

            self.index_manager.invalidate(major=doc.major, grade=doc.grade)

            return {
                "doc_id": doc.id,
                "doc_code": doc.doc_code,
                "parse_status": doc.parse_status,
                "blocks": len(res.blocks),
                "chunks": len(chunk_drafts),
                "reused_embeddings": reused_cnt,
                "courses": len(courses),
                "issues": res.stats.get("issues", {}),
                "tables": res.stats.get("tables", 0),
                "table_rows": res.stats.get("table_rows", 0),
            }
        except Exception as exc:
            db.rollback()
            doc.parse_status = "failed"
            db.commit()
            raise exc

    async def embed_pending_chunks(
        self,
        db: Session,
        *,
        doc_ids: list[int] | None = None,
        force: bool = False,
    ) -> dict[str, int]:
        """批量计算待嵌入（或 `force=True` 时全量）切片的向量并序列化为 float32 BLOB 存入 SQLite。"""
        if not self.embed.available:
            return {"embedded": 0, "skipped": 0, "failed": 0}

        q = db.query(Chunk)
        if doc_ids is not None:
            q = q.filter(Chunk.document_id.in_(doc_ids))
        if not force:
            q = q.filter(Chunk.embed_status != "done")
        chunks = q.order_by(Chunk.id.asc()).all()
        if not chunks:
            return {"embedded": 0, "skipped": 0, "failed": 0}

        embedded = 0
        failed = 0
        bs = self.settings.embed_batch_size
        ts = now_iso()

        for i in range(0, len(chunks), bs):
            batch = chunks[i : i + bs]
            texts = [c.text for c in batch]
            try:
                vecs = await self.embed.embed(texts, batch=bs)
                for ch, vec in zip(batch, vecs):
                    arr = np.asarray(vec, dtype=np.float32)
                    ch.embedding = arr.tobytes()
                    ch.embedding_dim = int(arr.shape[0])
                    ch.embedding_model = self.settings.embed_model
                    ch.embed_status = "done"
                    ch.updated_at = ts
                    embedded += 1
                db.commit()
            except ProviderError as exc:
                logger.warning("Batch embed failed: %s", exc.message)
                for ch in batch:
                    ch.embed_status = "failed"
                    failed += 1
                db.commit()

        self.index_manager.invalidate()
        return {"embedded": embedded, "skipped": 0, "failed": failed}

    async def trigger_parse_task(
        self, db: Session, doc_id: int
    ) -> dict[str, Any]:
        """启动受串行锁保护的异步解析+嵌入任务；若已有任务运行中则抛 409 `TASK_CONFLICT`。"""
        doc = db.query(Document).filter(Document.id == doc_id).first()
        if not doc:
            raise AppError("DOC_NOT_FOUND", f"文档 {doc_id} 不存在", status_code=404)
        if self._busy():
            raise AppError(
                "TASK_CONFLICT",
                "已有解析或索引重建任务正在执行，请稍后再试",
                status_code=409,
            )

        task_id = f"parse-{doc.id}-{doc.parse_version + 1}"
        rec = TaskRecord(task_id=task_id, status="running", progress=0.1)
        self._tasks[task_id] = rec

        async def _runner() -> None:
            async with self._op_lock:
                factory = get_session_factory()
                tdb = factory()
                try:
                    tdoc = tdb.query(Document).filter(Document.id == doc_id).first()
                    if tdoc is None:
                        rec.status = "failed"
                        rec.error = "Document deleted"
                        return
                    stats = await asyncio.to_thread(self.parse_and_persist_sync, tdb, tdoc)
                    rec.progress = 0.6
                    if self.embed.available:
                        emb_res = await self.embed_pending_chunks(tdb, doc_ids=[doc_id])
                        stats["embed"] = emb_res
                    rec.progress = 1.0
                    rec.status = "succeeded"
                    rec.result = stats
                except Exception as exc:
                    rec.status = "failed"
                    rec.error = str(exc)
                finally:
                    tdb.close()

        self._active_task = asyncio.create_task(_runner())
        return {
            "task_id": task_id,
            "doc_id": doc.id,
            "parse_version": doc.parse_version + 1,
            "status": "parsing",
        }

    async def trigger_rebuild_task(
        self, db: Session, *, doc_codes: list[str], force: bool
    ) -> dict[str, Any]:
        """启动受串行锁保护的索引重建与分区缓存预热任务；无待嵌入切片且非强制时直接跳过。"""
        chash = compute_corpus_hash(db)
        if self._busy():
            raise AppError(
                "TASK_CONFLICT",
                "已有解析或索引重建任务正在执行",
                status_code=409,
            )

        doc_ids = None
        pending = db.query(Chunk).filter(Chunk.embed_status != "done")
        if doc_codes:
            docs = db.query(Document.id, Document.doc_code).filter(Document.doc_code.in_(doc_codes)).all()
            if set(doc_codes) - {d.doc_code for d in docs}:
                raise AppError("DOC_NOT_FOUND", "指定的文档编号不存在", status_code=404)
            doc_ids = [d.id for d in docs]
            pending = pending.filter(Chunk.document_id.in_(doc_ids))
        pending_cnt = pending.count()
        if not force and pending_cnt == 0 and not doc_codes:
            return {"task_id": None, "status": "skipped", "corpus_hash": chash}

        task_id = f"rebuild-{chash[:8]}"
        rec = TaskRecord(task_id=task_id, status="running", progress=0.1)
        self._tasks[task_id] = rec

        async def _runner() -> None:
            async with self._op_lock:
                factory = get_session_factory()
                tdb = factory()
                try:
                    emb_res = await self.embed_pending_chunks(
                        tdb, doc_ids=doc_ids, force=force
                    )
                    self.index_manager.invalidate()
                    # Warm BM25 + matrix cache per online major/grade
                    targets = tdb.query(Document).filter(Document.revision_status == "final")
                    if doc_ids is not None:
                        targets = targets.filter(Document.id.in_(doc_ids))
                    for d in targets:
                        self.index_manager.get_partition(
                            tdb,
                            d.major,
                            d.grade,
                            include_unanswerable=(d.is_answerable == 0),
                            force_rebuild=True,
                        )
                    rec.progress = 1.0
                    rec.status = "succeeded"
                    rec.result = {
                        "embed": emb_res,
                        "corpus_hash": compute_corpus_hash(tdb),
                    }
                except Exception as exc:
                    rec.status = "failed"
                    rec.error = str(exc)
                finally:
                    tdb.close()

        self._active_task = asyncio.create_task(_runner())
        return {"task_id": task_id, "status": "running", "corpus_hash": chash}

    def _busy(self) -> bool:
        # Cover the scheduling gap before the background coroutine acquires its lock.
        return self._op_lock.locked() or (
            self._active_task is not None and not self._active_task.done()
        )

    async def update_table_block(
        self,
        db: Session,
        block_id: int,
        payload: TableBlockEditRequest,
    ) -> dict[str, Any]:
        """在线表格编辑器保存：仅对该表格块执行增量重切、按哈希复用向量并重嵌变更切片，同步课程与问题状态。"""
        if self._busy():
            raise AppError("TASK_CONFLICT", "索引任务正在执行，请稍后再编辑", status_code=409)
        async with self._op_lock:
            return await self._update_table_block(db, block_id, payload)

    async def _update_table_block(
        self, db: Session, block_id: int, payload: TableBlockEditRequest
    ) -> dict[str, Any]:
        blk = db.query(Block).filter(Block.id == block_id).first()
        if not blk:
            raise AppError("BLOCK_NOT_FOUND", f"块 {block_id} 不存在", status_code=404)
        if blk.block_type != "table":
            raise AppError("NOT_A_TABLE_BLOCK", "仅支持编辑表格块", status_code=422)

        doc = db.query(Document).filter(Document.id == blk.document_id).first()
        if not doc:
            raise AppError("DOC_NOT_FOUND", "关联文档不存在", status_code=404)

        old_sjson = json.loads(blk.structured_json) if blk.structured_json else {}
        old_tbl = old_sjson.get("table") or {}

        new_tbl = {
            "table_no": old_tbl.get("table_no") or blk.block_no,
            "header": [h.model_dump() for h in payload.header],
            "rows": [
                {
                    "row_no": r.row_no,
                    "page": r.page or blk.page_start,
                    "is_subtotal": r.is_subtotal,
                    "module_code": r.module_code,
                    "cells": r.cells,
                    "inherited_fields": r.inherited_fields,
                    **(
                        {"subtotal_note": r.subtotal_note or "本组列出的课程学分之和，非要求学分"}
                        if r.is_subtotal
                        else {}
                    ),
                }
                for r in payload.rows
            ],
            "footnotes": payload.footnotes,
        }
        old_sjson["table"] = new_tbl
        blk.structured_json = json.dumps(old_sjson, ensure_ascii=False)
        blk.text_plain = self.parser._table_to_plain(blk.heading or "", new_tbl)

        # 按 chunk_hash 保存旧向量，使本次编辑中未修改的表格行跳过外部 Embedding 调用
        old_chunks = db.query(Chunk).filter(Chunk.block_id == blk.id).all()
        old_emb_by_hash: dict[str, tuple[bytes, int | None, str | None]] = {
            c.chunk_hash: (c.embedding, c.embedding_dim, c.embedding_model)
            for c in old_chunks
            if c.embedding is not None and c.embed_status == "done"
        }

        db.query(Chunk).filter(Chunk.block_id == blk.id).delete()
        db.flush()

        draft = BlockDraft(
            block_type="table",
            block_no=blk.block_no,
            heading=blk.heading or "",
            path=blk.path,
            depth=blk.depth,
            page_start=blk.page_start,
            page_end=blk.page_end,
            order_index=blk.order_index,
            text_plain=blk.text_plain,
            structured_json=old_sjson,
            module_code=old_sjson.get("module_code"),
        )
        new_chunk_drafts = self.chunker.chunk_block(
            draft, major=doc.major, grade=doc.grade, doc_code=doc.doc_code
        )

        ts = now_iso()
        to_embed: list[Chunk] = []
        skipped_cached = 0
        reembedded = 0

        for cd in new_chunk_drafts:
            cached = old_emb_by_hash.get(cd.chunk_hash)
            if cached is not None:
                skipped_cached += 1
            ch = Chunk(
                block_id=blk.id,
                document_id=doc.id,
                chunk_type=cd.chunk_type,
                seq_in_block=cd.seq_in_block,
                text=cd.text,
                structured_json=json.dumps(cd.structured_json, ensure_ascii=False)
                if cd.structured_json is not None
                else None,
                major=cd.major,
                grade=cd.grade,
                doc_code=cd.doc_code,
                page_no=cd.page_no,
                row_no=cd.row_no,
                table_no=cd.table_no,
                course_code=cd.course_code,
                module_code=cd.module_code,
                token_len=cd.token_len,
                has_inherited=cd.has_inherited,
                is_subtotal=cd.is_subtotal,
                embed_status="done" if cached else "pending",
                embedding=cached[0] if cached else None,
                embedding_dim=cached[1] if cached else None,
                embedding_model=cached[2] if cached else None,
                chunk_hash=cd.chunk_hash,
                created_at=ts,
                updated_at=ts,
            )
            db.add(ch)
            if cached is None:
                to_embed.append(ch)
        db.flush()

        # 仅针对哈希发生变化的切片分批调用增量 Embedding
        if to_embed and self.embed.available:
            bs = self.settings.embed_batch_size
            for i in range(0, len(to_embed), bs):
                batch = to_embed[i : i + bs]
                try:
                    vecs = await self.embed.embed([c.text for c in batch], batch=bs)
                    for ch, vec in zip(batch, vecs):
                        arr = np.asarray(vec, dtype=np.float32)
                        ch.embedding = arr.tobytes()
                        ch.embedding_dim = int(arr.shape[0])
                        ch.embedding_model = self.settings.embed_model
                        ch.embed_status = "done"
                        reembedded += 1
                except ProviderError as exc:
                    logger.warning("Incremental block re-embed failed: %s", exc.message)
                    for ch in batch:
                        ch.embed_status = "failed"

        # 同步该表格块内提取出的课程结构化字段（名称/学分/模块）
        extracted_courses, _ = extract_courses_from_blocks([draft], doc.major, doc.grade)
        for c_dict in extracted_courses:
            existing_c = (
                db.query(Course)
                .filter(
                    Course.course_code == c_dict["course_code"],
                    Course.major == doc.major,
                    Course.grade == doc.grade,
                )
                .first()
            )
            if existing_c:
                existing_c.course_name_std = c_dict["course_name_std"]
                existing_c.credit = c_dict["credit"]
                existing_c.module_code = c_dict["module_code"]
            else:
                db.add(
                    Course(
                        course_code=c_dict["course_code"],
                        course_name_std=c_dict["course_name_std"],
                        credit=c_dict["credit"],
                        hours_lecture=c_dict["hours_lecture"],
                        hours_lab=c_dict["hours_lab"],
                        course_type=c_dict["course_type"],
                        module_code=c_dict["module_code"],
                        open_semester=c_dict["open_semester"],
                        prerequisites=c_dict["prerequisites"],
                        major=doc.major,
                        grade=doc.grade,
                        document_id=doc.id,
                    )
                )

        # 按请求标记人工已修复的解析问题；高危问题清零后文档自动从 needs_fix 恢复为 online
        if payload.resolve_issue_ids:
            for iss in (
                db.query(ParseIssue)
                .filter(ParseIssue.id.in_(payload.resolve_issue_ids))
                .all()
            ):
                iss.resolved = 1
                iss.resolution = "manual"
                iss.resolved_at = ts

        doc.parse_version += 1
        remaining_high = (
            db.query(ParseIssue)
            .filter(
                ParseIssue.document_id == doc.id,
                ParseIssue.severity == "high",
                ParseIssue.resolved == 0,
            )
            .count()
        )
        if remaining_high == 0 and doc.parse_status == "needs_fix":
            doc.parse_status = "online"

        db.add(
            AuditLog(
                ts=ts,
                event_type="manual_fix",
                payload_json=json.dumps(
                    {
                        "block_id": block_id,
                        "rechunked": len(new_chunk_drafts),
                        "reembedded": reembedded,
                        "skipped_cached": skipped_cached,
                    },
                    ensure_ascii=False,
                ),
            )
        )
        db.commit()
        self.index_manager.invalidate(major=doc.major, grade=doc.grade)

        return {
            "block_id": block_id,
            "rechunked": len(new_chunk_drafts),
            "reembedded": reembedded,
            "skipped_cached": skipped_cached,
            "parse_version": doc.parse_version,
        }

    # ------------------------------------------------------------------
    # Baselines CRUD & Import
    # ------------------------------------------------------------------
    def list_baselines(
        self,
        db: Session,
        *,
        major: str | None = None,
        grade: int | None = None,
    ) -> list[CurriculumBaseline]:
        q = db.query(CurriculumBaseline)
        if major:
            q = q.filter(CurriculumBaseline.major == major)
        if grade is not None:
            q = q.filter(CurriculumBaseline.grade == grade)
        return q.order_by(
            CurriculumBaseline.major.asc(),
            CurriculumBaseline.grade.asc(),
            CurriculumBaseline.module_code.asc(),
        ).all()

    def upsert_baseline(
        self, db: Session, item: BaselineInput, *, commit: bool = True
    ) -> CurriculumBaseline:
        """新增或更新培养方案模块学分基线，强制要求 `evidence_text` 原文依据非空。"""
        if not item.evidence_text.strip():
            raise AppError(
                code="EMPTY_EVIDENCE_TEXT",
                message="evidence_text 原文依据不能为空",
                status_code=422,
            )
        ts = now_iso()
        existing = (
            db.query(CurriculumBaseline)
            .filter(
                CurriculumBaseline.major == item.major,
                CurriculumBaseline.grade == item.grade,
                CurriculumBaseline.module_code == item.module_code,
            )
            .first()
        )
        if existing:
            existing.module_name = item.module_name
            existing.required_credit = item.required_credit
            existing.source_doc_code = item.source_doc_code
            existing.source_page = item.source_page
            existing.source_row_no = item.source_row_no
            existing.evidence_text = item.evidence_text.strip()
            existing.status = item.status
            existing.confirmed_by = item.confirmed_by
            existing.confirmed_at = ts if item.status == "confirmed" else existing.confirmed_at
            existing.note = item.note
            existing.updated_at = ts
            if commit:
                db.commit()
            else:
                db.flush()
            return existing

        bl = CurriculumBaseline(
            major=item.major,
            grade=item.grade,
            module_code=item.module_code,
            module_name=item.module_name,
            required_credit=item.required_credit,
            source_doc_code=item.source_doc_code,
            source_page=item.source_page,
            source_row_no=item.source_row_no,
            evidence_text=item.evidence_text.strip(),
            status=item.status,
            confirmed_by=item.confirmed_by,
            confirmed_at=ts if item.status == "confirmed" else None,
            note=item.note,
            created_at=ts,
            updated_at=ts,
        )
        db.add(bl)
        if commit:
            db.commit()
        else:
            db.flush()
        return bl

    def delete_baseline(self, db: Session, baseline_id: int) -> None:
        bl = (
            db.query(CurriculumBaseline)
            .filter(CurriculumBaseline.id == baseline_id)
            .first()
        )
        if not bl:
            raise AppError(
                code="BASELINE_NOT_FOUND",
                message=f"基线 {baseline_id} 不存在",
                status_code=404,
            )
        db.delete(bl)
        db.commit()

    def import_baselines(
        self, db: Session, items: list[BaselineInput]
    ) -> dict[str, int]:
        try:
            for item in items:
                self.upsert_baseline(db, item, commit=False)
            db.commit()
        except Exception:
            db.rollback()
            raise
        return {"imported": len(items)}
