"""成绩单解析、学分归集核算与模块缺口查询接口（§5.3.10–5.3.11）。

职责：
- 支持教务 HTML/文本粘贴解析（`parse-paste`）与 Excel/CSV/JSON 成绩单导入归集（`analyze`）；
- 查询指定模块缺口（`gap`）、读取最近一次归集快照（`latest`）及清空个人成绩单（`transcript`）；
- 所有数据严格隔离至当前登录用户的 `uid_{user.id}`，忽略客户端传入的 `student_hash`。

输入/输出：
- 输入：粘贴 HTML/文本、multipart `.xlsx`/`.csv` 文件或 `CreditAnalyzeRequest` JSON；
- 输出：结构化成绩行、学分对账报告、GPA 汇总、通识分布及模块缺口报告。

上下游调用关系：
- 上游：`app.main` 挂载于 `/api/credit`，前端学分归集分析页调用；
- 下游：调用 `parse_paste_transcript`、`parse_transcript_file`、`VersionResolver` 与 `ServiceRegistry.credit`。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.api.deps import ServiceRegistry, get_registry
from app.core.auth import require_user
from app.core.errors import AppError
from app.db.models import User
from app.db.session import get_db
from app.modules.credit.file_parser import parse_transcript_file
from app.modules.credit.paste_parser import parse_paste_transcript
from app.modules.version.resolver import VersionResolver
from app.schemas.credit import (
    CreditAnalyzeRequest,
    CreditAnalyzeResponse,
    GapReportResponse,
    LatestCreditResponse,
    ParsePasteRequest,
    ParsePasteResponse,
)

router = APIRouter(prefix="/api/credit", tags=["credit"])


@router.post("/parse-paste", response_model=ParsePasteResponse)
def parse_paste(
    req: ParsePasteRequest,
    _user: User = Depends(require_user),
) -> ParsePasteResponse:
    """解析教务系统复制粘贴的 HTML/纯文本成绩单，并与已有行去重合并。"""
    try:
        return parse_paste_transcript(
            html=req.html, text=req.text, existing_rows=req.existing_rows
        )
    except ValueError as exc:
        raise AppError("INVALID_TRANSCRIPT", "请检查粘贴的成绩和学分", 422) from exc


async def _read_transcript(request: Request) -> tuple[CreditAnalyzeRequest, str]:
    """从 JSON 或 `multipart/form-data` 请求中读取并校验成绩单载荷。"""
    if "multipart/form-data" not in request.headers.get("content-type", "").lower():
        return CreditAnalyzeRequest.model_validate(await request.json()), "paste"

    async with request.form(max_files=1) as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise AppError("MISSING_FILE", "请上传 .xlsx 或 .csv 成绩单", 422)
        req = CreditAnalyzeRequest(
            major=str(form.get("major") or "软件工程"),
            enrollment_ym=str(form.get("enrollment_ym") or "").strip() or None,
            grade=form.get("grade") or None,
            manual_overrides=json.loads(str(form.get("manual_overrides") or "{}")),
        )
        limit = 5 * 1024 * 1024
        content = await upload.read(limit + 1)
        if len(content) > limit:
            raise AppError("FILE_TOO_LARGE", "成绩单不能超过 5 MB", 413)
        req.rows = await run_in_threadpool(parse_transcript_file, upload.filename, content)
        return req, "excel" if upload.filename.lower().endswith(".xlsx") else "csv"


@router.post("/analyze", response_model=CreditAnalyzeResponse)
async def analyze_credit(
    request: Request,
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> CreditAnalyzeResponse:
    """导入（或复用库中已有）成绩单并执行确定性学分归集、GPA 统计与对账核验。

    同时兼容 `multipart/form-data`（上传 `.xlsx`/`.csv`）与 `application/json`（粘贴行/仅重算）。
    """
    try:
        req, source = await _read_transcript(request)
    except ValueError as exc:
        raise AppError("INVALID_TRANSCRIPT", "请检查成绩单、年级和手动归类参数", 422) from exc
    return await run_in_threadpool(_analyze, db, reg, current_user.id, req, source)


def _analyze(
    db: Session, reg: ServiceRegistry, user_id: int, req: CreditAnalyzeRequest, source: str
) -> CreditAnalyzeResponse:
    """在单一数据库事务内执行成绩导入与汇总，失败时避免半提交覆盖旧数据。"""
    vr = VersionResolver()
    # 强制使用登录用户 ID 派生隔离键，防止越权读写他人成绩数据
    student_hash = f"uid_{user_id}"
    major, enrollment_ym, grade = req.major, req.enrollment_ym, req.grade
    rows, manual_overrides = req.rows, req.manual_overrides

    if enrollment_ym and grade is None:
        mapped_g, err = vr.map_enrollment_ym_to_grade(db, enrollment_ym, major)
        if mapped_g is None:
            raise AppError("R_VERSION_MISSING", err or "无对应版本", status_code=422)
        grade = mapped_g

    if rows:
        reg.credit.import_transcript(
            db,
            student_hash=student_hash,
            major=major,
            grade=grade,
            rows=rows,
            source=source,
            manual_overrides=manual_overrides,
            user_id=user_id,
            commit=False,
        )

    summary = reg.credit.summarize(
        db,
        student_hash,
        grade=grade,
        major=major,
        manual_overrides=manual_overrides,
        commit=False,
    )
    db.commit()
    return summary


@router.get("/gap", response_model=GapReportResponse)
def get_credit_gap(
    student_hash: str | None = Query(default=None),
    grade: int | None = Query(default=None),
    enrollment_ym: str | None = Query(default=None),
    major: str = Query(default="软件工程"),
    module_code: str = Query(..., min_length=1),
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> GapReportResponse:
    """计算当前用户在指定专业/版本与模块下的已修学分、缺口及未修课程清单。"""
    _ = student_hash  # ignored; always scoped to authenticated user
    effective_hash = f"uid_{current_user.id}"
    target_grade = grade
    if target_grade is None and enrollment_ym:
        mapped_g, err = VersionResolver().map_enrollment_ym_to_grade(
            db, enrollment_ym, major
        )
        if mapped_g is None:
            raise AppError("R_VERSION_MISSING", err or "无对应版本", status_code=422)
        target_grade = mapped_g
    if target_grade is None:
        avail = VersionResolver().available_versions(db, major, include_unanswerable=False)
        target_grade = avail[-1]["grade"] if avail else 2024

    return reg.credit.gaps(
        db,
        student_hash=effective_hash,
        grade=target_grade,
        module_code=module_code,
        major=major,
    )


@router.get("/latest", response_model=LatestCreditResponse)
def get_latest_credit(
    major: str | None = Query(default=None),
    grade: int | None = Query(default=None),
    enrollment_ym: str | None = Query(default=None),
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> LatestCreditResponse:
    """读取当前用户已导入的最近一份成绩单明细及实时归集摘要。"""
    target_grade = grade
    if target_grade is None and enrollment_ym and major:
        mapped_g, err = VersionResolver().map_enrollment_ym_to_grade(
            db, enrollment_ym, major
        )
        if mapped_g is None:
            raise AppError("R_VERSION_MISSING", err or "无对应版本", status_code=422)
        target_grade = mapped_g
    res = reg.credit.get_latest(
        db,
        student_hash=f"uid_{current_user.id}",
        major=major,
        grade=target_grade,
    )
    return LatestCreditResponse(**res)


@router.delete("/transcript")
def clear_transcript(
    major: str | None = Query(default=None),
    current_user: User = Depends(require_user),
    db: Session = Depends(get_db),
    reg: ServiceRegistry = Depends(get_registry),
) -> dict[str, int]:
    """清空当前用户在指定专业（或全部专业）下保存的个人成绩单记录。"""
    deleted = reg.credit.clear_transcript(
        db, student_hash=f"uid_{current_user.id}", major=major
    )
    return {"deleted": deleted}
