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
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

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
    PasteTranscriptRow,
)

router = APIRouter(prefix="/api/credit", tags=["credit"])


@router.post("/parse-paste", response_model=ParsePasteResponse)
def parse_paste(
    req: ParsePasteRequest,
    _user: User = Depends(require_user),
) -> ParsePasteResponse:
    """解析教务系统复制粘贴的 HTML/纯文本成绩单，并与已有行去重合并。"""
    return parse_paste_transcript(
        html=req.html, text=req.text, existing_rows=req.existing_rows
    )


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
    ctype = (request.headers.get("content-type") or "").lower()
    vr = VersionResolver()
    # 强制使用登录用户 ID 派生隔离键，防止越权读写他人成绩数据
    student_hash = f"uid_{current_user.id}"

    if "multipart/form-data" in ctype:
        form = await request.form()
        major = str(form.get("major") or "软件工程")
        enrollment_ym = str(form.get("enrollment_ym") or "").strip() or None
        raw_grade = form.get("grade")
        grade = int(raw_grade) if raw_grade not in (None, "") else None
        overrides_raw = form.get("manual_overrides")
        manual_overrides: dict[str, str] = (
            json.loads(str(overrides_raw)) if overrides_raw else {}
        )
        up = form.get("file")
        if up is None or not hasattr(up, "read"):
            raise AppError("MISSING_FILE", "请上传 .xlsx 或 .csv 成绩单", status_code=422)
        content = await up.read()
        rows = parse_transcript_file(getattr(up, "filename", "transcript.csv"), content)
        source = "excel" if str(getattr(up, "filename", "")).lower().endswith(".xlsx") else "csv"
    else:
        body = await request.json()
        req = CreditAnalyzeRequest(**body)
        major = req.major
        enrollment_ym = req.enrollment_ym
        grade = req.grade
        manual_overrides = req.manual_overrides
        rows = req.rows
        source = "paste"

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
            user_id=current_user.id,
        )

    return reg.credit.summarize(
        db,
        student_hash,
        grade=grade,
        major=major,
        manual_overrides=manual_overrides,
    )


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
