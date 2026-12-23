"""CreditAggregator: 4-level mapping, retake dedup, conservation reconciliation, gap list (§4.11 + §6.4)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings, now_iso
from app.core.errors import AppError
from app.db.models import AuditLog, Course, CurriculumBaseline, Module, StudentTranscript
from app.modules.normalizer.normalizer import CourseNormalizer
from app.schemas.credit import (
    CreditAnalyzeResponse,
    GapReportResponse,
    ModuleCreditItem,
    PasteTranscriptRow,
    ReconciliationReport,
)

MANDATORY_DISCLAIMER = (
    "本结果由系统按课程编号与教务课程性质归集计算，不构成毕业资格认定，最终以教务审核为准。"
)

_FAIL_RAW_SET = {"F", "不及格", "未通过", "不通过", "不合格", "缺考", "取消", "作弊"}

_NON_DEGREE_NAME_KWS = ("军事技能", "第二课堂", "生产劳动", "劳动教育")

_NATURE_TO_MODULE = [
    ("第二课堂", "非学位课程"),
    ("生产劳动", "非学位课程"),
    ("劳动教育", "非学位课程"),
    ("军事技能", "非学位课程"),
    ("思政", "公共基础课"),
    ("军事", "公共基础课"),
    ("体育", "公共基础课"),
    ("外语", "公共基础课"),
    ("公共基础", "公共基础课"),
    ("通识", "通识教育课"),
    ("专业类平台", "专业平台课"),
    ("专业平台", "专业平台课"),
    ("专业基础", "专业基础课"),
    ("专业核心", "专业核心课"),
    ("个性/专业选修", "个性选修课"),
    ("个性选修", "个性选修课"),
    ("专业选修", "专业选修课"),
    ("创新创业", "创新创业教育课"),
]

_CAT_PREFIX_RE = re.compile(r"^\d{3}([A-Z]{2})")

_CAT_TO_MODULE = {
    "GS": "公共基础课",
    "GT": "公共基础课",
    "GY": "公共基础课",
    "GJ": "公共基础课",
    "GX": "公共基础课",
    "GL": "公共基础课",
    "GQ": "非学位课程",
    "TG": "通识教育课",
    "TD": "通识教育课",
    "TS": "通识教育课",
    "TK": "通识教育课",
    "TR": "通识教育课",
    "TH": "通识教育课",
    "TY": "通识教育课",
    "ZP": "专业平台课",
    "ZH": "专业核心课",
    "ZX": "个性选修课",
    "CL": "创新创业教育课",
    "CS": "创新创业教育课",
    "CJ": "创新创业教育课",
}


def _resolve_target_module(
    raw_mod: str | None,
    grade: int | None,
    has_non_degree_baseline: bool,
) -> str | None:
    if not raw_mod:
        return None
    m = raw_mod
    if m == "非学位课程" and not has_non_degree_baseline:
        return "公共基础课"
    if grade == 2020:
        if m == "专业基础课":
            return "专业平台课"
        if m == "专业选修课":
            return "个性选修课"
    elif grade is not None and grade >= 2024:
        if m == "专业平台课":
            return "专业基础课"
        if m == "个性选修课":
            return "专业选修课"
    return m


def _is_row_passed(row: PasteTranscriptRow) -> bool:
    if row.score_num is not None:
        return row.score_num >= 60.0
    raw = (row.score_raw or "").strip()
    if not raw:
        return True
    if raw.upper() in _FAIL_RAW_SET or raw in _FAIL_RAW_SET:
        return False
    m = re.fullmatch(r"\d+(?:\.\d+)?", raw)
    if m:
        return float(raw) >= 60.0
    return True


def _map_by_jw_nature(
    course_nature: str | None,
    course_attr: str | None,
    *,
    course_name: str = "",
    grade: int | None = None,
    has_non_degree_baseline: bool = False,
) -> str | None:
    if has_non_degree_baseline and any(kw in course_name for kw in _NON_DEGREE_NAME_KWS):
        return "非学位课程"
    text = f"{course_nature or ''} {course_attr or ''}".strip()
    if not text:
        return None
    for kw, mod in _NATURE_TO_MODULE:
        if kw in text:
            return _resolve_target_module(mod, grade, has_non_degree_baseline)
    return None


def _map_by_prefix(
    course_code: str | None,
    *,
    course_name: str = "",
    grade: int | None = None,
    has_non_degree_baseline: bool = False,
) -> str | None:
    if not course_code:
        return None
    up = course_code.strip().upper()
    if has_non_degree_baseline and (
        any(kw in course_name for kw in _NON_DEGREE_NAME_KWS)
        or re.match(r"^(?:\d{3}GQ|104GT0(?:01|20))", up)
    ):
        return "非学位课程"
    m = _CAT_PREFIX_RE.match(up)
    if m:
        raw_mod = _CAT_TO_MODULE.get(m.group(1))
        if raw_mod:
            return _resolve_target_module(raw_mod, grade, has_non_degree_baseline)
    return None


def _score_rank_tuple(rec: StudentTranscript, idx: int) -> tuple[int, float, str, int]:
    """Sorting key for retake deduplication."""
    passed_flag = 1 if rec.is_passed else 0
    num = rec.score_num if rec.score_num is not None else (60.0 if rec.is_passed else 0.0)
    sem = rec.semester or ""
    return (passed_flag, num, sem, idx)


class CreditAggregator:
    """Deterministic credit aggregation, 4-level mapping, and conservation check."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def import_transcript(
        self,
        db: Session,
        *,
        student_hash: str,
        major: str,
        grade: int | None,
        rows: list[PasteTranscriptRow],
        source: str = "paste",
        manual_overrides: dict[str, str] | None = None,
        user_id: int | None = None,
    ) -> list[StudentTranscript]:
        """Persist transcript records with 4-level module mapping (replacing prior rows for student_hash)."""
        db.query(StudentTranscript).filter(
            StudentTranscript.student_hash == student_hash,
            StudentTranscript.major == major,
        ).delete()

        overrides = manual_overrides or {}
        normalizer = CourseNormalizer(db=db, settings=self.settings)

        courses_by_code: dict[str, list[Course]] = {}
        has_non_degree_baseline = False
        if grade is not None:
            for c in (
                db.query(Course)
                .filter(Course.major == major, Course.grade == grade)
                .all()
            ):
                courses_by_code.setdefault(c.course_code.upper(), []).append(c)
            has_non_degree_baseline = (
                db.query(CurriculumBaseline)
                .filter(
                    CurriculumBaseline.major == major,
                    CurriculumBaseline.grade == grade,
                    CurriculumBaseline.module_code == "非学位课程",
                    CurriculumBaseline.status != "deprecated",
                )
                .first()
                is not None
            )

        ts = now_iso()
        inserted: list[StudentTranscript] = []
        for r in rows:
            ccode = (r.course_code or "").strip().upper() or None
            cname = r.course_name.strip()
            override_key_name = f"{cname}|{r.credit}"
            override_key_code = ccode or ""

            is_passed = 1 if _is_row_passed(r) else 0
            score_num = r.score_num
            if score_num is None and r.score_raw:
                if re.fullmatch(r"\d+(?:\.\d+)?", r.score_raw.strip()):
                    score_num = float(r.score_raw.strip())

            module_code: str | None = None
            match_method = "none"
            match_score = 0.0
            match_status = "unmatched"
            norm_code = ccode
            norm_name = cname

            # Check manual overrides first
            if override_key_code and override_key_code in overrides:
                module_code = overrides[override_key_code]
                match_method = "manual"
                match_score = 1.0
                match_status = "manual"
            elif override_key_name in overrides:
                module_code = overrides[override_key_name]
                match_method = "manual"
                match_score = 1.0
                match_status = "manual"
            elif cname in overrides:
                module_code = overrides[cname]
                match_method = "manual"
                match_score = 1.0
                match_status = "manual"
            else:
                # L1: exact course_code in same (major, grade)
                if has_non_degree_baseline and (
                    any(kw in cname for kw in _NON_DEGREE_NAME_KWS)
                    or (ccode and re.match(r"^(?:\d{3}GQ|104GT0(?:01|20))", ccode))
                ):
                    module_code = "非学位课程"
                    match_method = "code"
                    match_score = 1.0
                    match_status = "matched"
                elif ccode and ccode in courses_by_code:
                    hits = courses_by_code[ccode]
                    mods = list(
                        {
                            _resolve_target_module(h.module_code, grade, has_non_degree_baseline)
                            for h in hits
                            if h.module_code
                        }
                    )
                    mods = [m for m in mods if m]
                    if len(mods) == 1:
                        module_code = mods[0]
                        norm_name = hits[0].course_name_std
                        match_method = "code"
                        match_score = 1.0
                        match_status = "matched"
                    elif len(mods) > 1:
                        # Prefer jw course_nature to break tie
                        jw_mod = _map_by_jw_nature(
                            r.course_nature,
                            r.course_attr,
                            course_name=cname,
                            grade=grade,
                            has_non_degree_baseline=has_non_degree_baseline,
                        )
                        if jw_mod in mods:
                            module_code = jw_mod
                            match_method = "code"
                            match_score = 1.0
                            match_status = "matched"
                        else:
                            match_method = "code"
                            match_score = 0.9
                            match_status = "ambiguous"

                # L2: jw course_nature + course_attr
                if match_status == "unmatched":
                    jw_mod = _map_by_jw_nature(
                        r.course_nature,
                        r.course_attr,
                        course_name=cname,
                        grade=grade,
                        has_non_degree_baseline=has_non_degree_baseline,
                    )
                    if jw_mod:
                        module_code = jw_mod
                        match_method = "jw_nature"
                        match_score = 0.95
                        match_status = "matched"

                # L3: course_code prefix rules
                if match_status == "unmatched" and ccode:
                    pfx_mod = _map_by_prefix(
                        ccode,
                        course_name=cname,
                        grade=grade,
                        has_non_degree_baseline=has_non_degree_baseline,
                    )
                    if pfx_mod:
                        module_code = pfx_mod
                        match_method = "prefix"
                        match_score = 0.9
                        match_status = "matched"

                # L4: codeless fallback (name + credit in same major/grade)
                if match_status == "unmatched" and grade is not None:
                    n_hits = normalizer.normalize(
                        cname,
                        grade,
                        major=major,
                        mode="credit",
                        ctx_credit=r.credit,
                    )
                    if n_hits and n_hits[0].course_code:
                        h = n_hits[0]
                        norm_code = h.course_code
                        norm_name = h.course_name or cname
                        c_mods = list(
                            {
                                c["module_code"]
                                for c in h.candidates
                                if c.get("module_code")
                            }
                        )
                        if h.ambiguous and len(c_mods) > 1:
                            match_method = "name_credit" if h.method == "std_name" else h.method
                            match_score = h.score
                            match_status = "ambiguous"
                        elif c_mods:
                            module_code = c_mods[0]
                            match_method = "name_credit" if h.method == "std_name" else h.method
                            match_score = h.score
                            match_status = "matched"

            rec = StudentTranscript(
                user_id=user_id,
                student_hash=student_hash,
                major=major,
                grade=grade,
                course_code_raw=ccode,
                course_name_raw=cname,
                course_code_norm=norm_code,
                course_name_norm=norm_name,
                department=r.department,
                credit=float(r.credit),
                hours=r.hours,
                score_raw=r.score_raw,
                score_num=score_num,
                grade_point=r.grade_point,
                score_flag=r.score_flag,
                is_passed=is_passed,
                semester=r.semester,
                retake_semester=r.retake_semester,
                exam_method=r.exam_method,
                exam_nature=r.exam_nature,
                course_attr_raw=r.course_attr,
                course_nature_raw=r.course_nature,
                gen_ed_category=r.gen_ed_category,
                module_code=module_code,
                match_method=match_method,
                match_score=match_score,
                match_status=match_status,
                source=source,
                imported_at=ts,
            )
            db.add(rec)
            inserted.append(rec)

        db.commit()
        return inserted

    def summarize(
        self,
        db: Session,
        student_hash: str,
        *,
        grade: int | None,
        major: str | None = None,
        manual_overrides: dict[str, str] | None = None,
    ) -> CreditAnalyzeResponse:
        target_major = major or self.settings.default_major
        records = (
            db.query(StudentTranscript)
            .filter(
                StudentTranscript.student_hash == student_hash,
                StudentTranscript.major == target_major,
            )
            .order_by(StudentTranscript.id.asc())
            .all()
        )

        # Apply manual overrides dynamically on existing records if provided
        if manual_overrides:
            for rec in records:
                k_name = f"{rec.course_name_raw}|{rec.credit}"
                k_code = (rec.course_code_raw or "").upper()
                chosen = (
                    manual_overrides.get(k_code)
                    or manual_overrides.get(k_name)
                    or manual_overrides.get(rec.course_name_raw)
                )
                if chosen:
                    rec.module_code = chosen
                    rec.match_method = "manual"
                    rec.match_status = "manual"
            db.commit()

        raw_total_credit = round(sum(r.credit for r in records), 2)

        # Group by course identity for retake deduplication
        grouped: dict[str, list[tuple[int, StudentTranscript]]] = {}
        for idx, rec in enumerate(records):
            gkey = (rec.course_code_norm or rec.course_code_raw or rec.course_name_raw).strip().upper()
            grouped.setdefault(gkey, []).append((idx, rec))

        failed_excluded = 0.0
        retake_dedup = 0.0
        unmatched_credit = 0.0
        matched_earned = 0.0
        earned_by_mod: dict[str, float] = {}
        ambiguous_list: list[dict[str, Any]] = []
        unmatched_list: list[dict[str, Any]] = []

        normalizer = CourseNormalizer(db=db, settings=self.settings)

        for _gkey, items in grouped.items():
            # Select winner according to dedup_policy
            if self.settings.dedup_policy == "latest":
                winner_idx, winner = max(
                    items, key=lambda x: ((1 if x[1].is_passed else 0), x[1].semester or "", x[0])
                )
            elif self.settings.dedup_policy == "passed_first":
                winner_idx, winner = max(
                    items, key=lambda x: (1 if x[1].is_passed else 0, x[0])
                )
            else:  # max_score
                winner_idx, winner = max(
                    items, key=lambda x: _score_rank_tuple(x[1], x[0])
                )

            # Account for non-winner duplicates
            for idx, rec in items:
                if idx == winner_idx:
                    continue
                if not rec.is_passed:
                    failed_excluded += rec.credit
                else:
                    retake_dedup += rec.credit

            # Account for winner
            if not winner.is_passed:
                failed_excluded += winner.credit
                continue

            if winner.match_status in ("matched", "manual") and winner.module_code:
                matched_earned += winner.credit
                earned_by_mod[winner.module_code] = round(
                    earned_by_mod.get(winner.module_code, 0.0) + winner.credit, 2
                )
            elif winner.match_status == "ambiguous":
                unmatched_credit += winner.credit
                cands: list[str] = []
                if grade is not None:
                    nh = normalizer.normalize(
                        winner.course_name_raw,
                        grade,
                        major=target_major,
                        mode="credit",
                        ctx_credit=winner.credit,
                    )
                    if nh:
                        cands = list(
                            dict.fromkeys(
                                c["module_code"]
                                for c in nh[0].candidates
                                if c.get("module_code")
                            )
                        )
                ambiguous_list.append(
                    {
                        "course_code": winner.course_code_raw,
                        "course_name": winner.course_name_raw,
                        "credit": winner.credit,
                        "candidates": cands or ["专业基础课", "专业选修课"],
                    }
                )
            else:
                unmatched_credit += winner.credit
                unmatched_list.append(
                    {
                        "course_code": winner.course_code_raw,
                        "course_name": winner.course_name_raw,
                        "credit": winner.credit,
                        "course_nature": winner.course_nature_raw,
                    }
                )

        # Load baselines for (major, grade)
        baselines_by_mod: dict[str, CurriculumBaseline] = {}
        if grade is not None:
            for b in (
                db.query(CurriculumBaseline)
                .filter(
                    CurriculumBaseline.major == target_major,
                    CurriculumBaseline.grade == grade,
                    CurriculumBaseline.status != "deprecated",
                )
                .all()
            ):
                baselines_by_mod[b.module_code] = b

        all_mod_codes = list(
            dict.fromkeys(list(baselines_by_mod.keys()) + list(earned_by_mod.keys()))
        )
        modules_out: list[ModuleCreditItem] = []
        baseline_missing: list[str] = []
        warnings: list[str] = []

        for mcode in all_mod_codes:
            earned = round(earned_by_mod.get(mcode, 0.0), 1)
            bl = baselines_by_mod.get(mcode)
            if bl is None:
                baseline_missing.append(mcode)
                modules_out.append(
                    ModuleCreditItem(
                        module_code=mcode,
                        module_name=mcode,
                        earned_credit=earned,
                        required_credit=None,
                        gap=None,
                        baseline_status="missing",
                    )
                )
            elif bl.status == "draft":
                gap_val = round(bl.required_credit - earned, 1)
                modules_out.append(
                    ModuleCreditItem(
                        module_code=mcode,
                        module_name=bl.module_name,
                        earned_credit=earned,
                        required_credit=bl.required_credit,
                        gap=gap_val,
                        baseline_status="draft",
                    )
                )
                warnings.append(f"{mcode}（{bl.module_name}）基线为待确认草稿（draft）")
            else:
                gap_val = round(bl.required_credit - earned, 1)
                modules_out.append(
                    ModuleCreditItem(
                        module_code=mcode,
                        module_name=bl.module_name,
                        earned_credit=earned,
                        required_credit=bl.required_credit,
                        gap=gap_val,
                        baseline_status="confirmed",
                    )
                )

        if baseline_missing:
            warnings.append(
                f"以下模块基线尚未建档，暂不计算差值：{', '.join(baseline_missing)}"
            )

        # §6.4.1 Conservation reconciliation hard check
        sum_modules = round(sum(m.earned_credit for m in modules_out), 2)
        lhs = round(matched_earned + unmatched_credit + retake_dedup + failed_excluded, 2)
        diff_total = round(abs(lhs - raw_total_credit), 4)
        diff_mod = round(abs(round(matched_earned, 2) - sum_modules), 4)
        passed = diff_total < 0.01 and diff_mod < 0.01

        reconciliation = ReconciliationReport(
            raw_total_credit=raw_total_credit,
            earned_credit=round(matched_earned, 2),
            failed_excluded=round(failed_excluded, 2),
            retake_dedup=round(retake_dedup, 2),
            unmatched_credit=round(unmatched_credit, 2),
            diff=max(diff_total, diff_mod),
            passed=passed,
        )

        if not passed:
            db.add(
                AuditLog(
                    ts=now_iso(),
                    event_type="api_error",
                    payload_json=json.dumps(
                        {
                            "reason": "credit_conservation_failed",
                            "student_hash": student_hash,
                            "reconciliation": reconciliation.model_dump(),
                        },
                        ensure_ascii=False,
                    ),
                )
            )
            db.commit()
            raise AppError(
                code="RECONCILIATION_FAILED",
                message="分项守恒对账校验未通过，已阻断输出",
                status_code=500,
                detail=reconciliation.model_dump(),
            )

        return CreditAnalyzeResponse(
            student_hash=student_hash,
            major=target_major,
            grade=grade,
            total_earned=round(matched_earned, 1),
            modules=modules_out,
            baseline_missing=baseline_missing,
            ambiguous=ambiguous_list,
            unmatched=unmatched_list,
            reconciliation=reconciliation,
            warnings=warnings,
            disclaimer=MANDATORY_DISCLAIMER,
        )

    def gaps(
        self,
        db: Session,
        *,
        student_hash: str,
        grade: int,
        module_code: str,
        major: str | None = None,
    ) -> GapReportResponse:
        target_major = major or self.settings.default_major
        summary = self.summarize(db, student_hash, grade=grade, major=target_major)
        mod_item = next(
            (m for m in summary.modules if m.module_code == module_code), None
        )
        earned = mod_item.earned_credit if mod_item else 0.0
        req_cred = mod_item.required_credit if mod_item else None
        gap_val = mod_item.gap if mod_item else None
        bl_status = mod_item.baseline_status if mod_item else "missing"
        mod_name = mod_item.module_name if mod_item else module_code

        taken_codes = {
            (r.course_code_norm or r.course_code_raw or "").upper()
            for r in db.query(StudentTranscript)
            .filter(
                StudentTranscript.student_hash == student_hash,
                StudentTranscript.major == target_major,
                StudentTranscript.is_passed == 1,
            )
            .all()
            if (r.course_code_norm or r.course_code_raw)
        }

        all_grade_courses = (
            db.query(Course)
            .filter(
                Course.major == target_major,
                Course.grade == grade,
            )
            .all()
        )
        pool_courses = [
            c
            for c in all_grade_courses
            if c.module_code == module_code
            or _resolve_target_module(c.module_code, grade, False) == module_code
        ]
        missing_courses = [
            {
                "course_code": c.course_code,
                "course_name": c.course_name_std,
                "credit": c.credit,
                "course_type": c.course_type,
                "note": "选课池内课程，非全部为必修要求",
            }
            for c in pool_courses
            if c.course_code.upper() not in taken_codes
        ]

        return GapReportResponse(
            module_code=module_code,
            module_name=mod_name,
            earned_credit=earned,
            required_credit=req_cred,
            gap=gap_val,
            baseline_status=bl_status,
            missing_courses=missing_courses,
            note="缺口清单仅列出方案中未见于成绩记录的课程，不表示必须修读",
            disclaimer=MANDATORY_DISCLAIMER,
        )

    def get_latest(
        self,
        db: Session,
        *,
        student_hash: str,
        major: str | None = None,
        grade: int | None = None,
    ) -> dict[str, Any]:
        q = db.query(StudentTranscript).filter(
            StudentTranscript.student_hash == student_hash
        )
        if major:
            q = q.filter(StudentTranscript.major == major)
        records = q.order_by(StudentTranscript.id.asc()).all()
        if not records:
            return {
                "has_data": False,
                "major": major,
                "grade": grade,
                "rows": [],
                "summary": None,
            }

        if major:
            target_major = major
        else:
            latest_rec = max(records, key=lambda r: (r.imported_at or "", r.id))
            target_major = latest_rec.major
            records = [r for r in records if r.major == target_major]

        target_grade = (
            grade
            if grade is not None
            else next((r.grade for r in records if r.grade is not None), None)
        )
        rows = [
            PasteTranscriptRow(
                course_code=r.course_code_raw,
                course_name=r.course_name_raw,
                department=r.department,
                credit=r.credit,
                hours=r.hours,
                score_raw=r.score_raw,
                score_num=r.score_num,
                grade_point=r.grade_point,
                score_flag=r.score_flag,
                semester=r.semester,
                retake_semester=r.retake_semester,
                exam_method=r.exam_method,
                exam_nature=r.exam_nature,
                course_attr=r.course_attr_raw,
                course_nature=r.course_nature_raw,
                gen_ed_category=r.gen_ed_category,
            )
            for r in records
        ]
        summary = self.summarize(
            db, student_hash, grade=target_grade, major=target_major
        )
        return {
            "has_data": True,
            "major": target_major,
            "grade": target_grade,
            "rows": rows,
            "summary": summary,
        }

    def clear_transcript(
        self,
        db: Session,
        *,
        student_hash: str,
        major: str | None = None,
    ) -> int:
        q = db.query(StudentTranscript).filter(
            StudentTranscript.student_hash == student_hash
        )
        if major:
            q = q.filter(StudentTranscript.major == major)
        deleted = q.delete()
        db.commit()
        return int(deleted)
