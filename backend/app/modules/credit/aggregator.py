"""学分归集器：4 级课程模块映射、重修/补考去重、分项守恒对账及缺口分析（§4.11 + §6.4）。

输入：学生哈希、专业/年级、`PasteTranscriptRow` 成绩单列表及可选的手动模块覆写映射。
输出：`StudentTranscript` 持久化记录、`CreditAnalyzeResponse`、`GapReportResponse` 及供个性化问答使用的 `build_chat_profile` 字典。
上下游：由学分路由与 `ChatPipeline` 调用；依赖 `CourseNormalizer` 与 `StudentTranscript`/`Course`/`CurriculumBaseline`/`Chunk`/`AuditLog` 表。
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings, now_iso
from app.core.errors import AppError
from app.db.models import AuditLog, Chunk, Course, CurriculumBaseline, Module, StudentTranscript
from app.modules.normalizer.normalizer import CourseNormalizer
from app.schemas.credit import (
    CreditAnalyzeResponse,
    GapReportResponse,
    GpaSummary,
    ModuleCreditItem,
    PasteTranscriptRow,
    ReconciliationReport,
)

_PASS_FAIL_RAW_SET = {"P", "PASS", "通过", "合格"}
_REQUIRED_DEFAULT_MODULES = {"公共基础课", "专业平台课", "专业基础课", "创新创业教育课"}
_PROFESSIONAL_MODULES = {"专业平台课", "专业基础课", "专业核心课", "个性选修课", "专业选修课"}
_SEASON_ORDER = {"夏": 0, "秋": 1, "冬": 2, "春": 3}


def _is_retake_or_makeup(rec: StudentTranscript) -> bool:
    """识别单行成绩记录是否为重修或补考（依赖补重学期或考试性质字段）。"""
    nat = (rec.exam_nature or "").strip()
    rsem = (rec.retake_semester or "").strip()
    return bool(rsem) or ("重修" in nat) or ("补考" in nat)


def _semester_sort_key(sem: str) -> tuple[str, int, str]:
    """生成学期的自然排序键（学年 + 季节顺序：夏<秋<冬<春）。"""
    s = (sem or "").strip()
    m = re.match(r"^(20\d{2}-20\d{2})([春夏秋冬])", s)
    if m:
        return (m.group(1), _SEASON_ORDER.get(m.group(2), 9), s)
    return ("9999-9999", 9, s)

# 2020版《原则意见》p3-p4 & p6 附件1：7个通识模块，至少跨4个模块修满10学分
_SCIENCE_ENG_MAJORS = {"软件工程", "网络空间安全"}
_HUMANITIES_SOC_MAJORS = {"新闻学", "广播电视学", "广告学", "播音与主持艺术"}
_GEN_ED_2020_ALL = [
    "国学经典与中华文化",
    "文明对话与世界视野",
    "社会研究与当代中国",
    "科学探索与技术创新",
    "数据科学与人工智能",
    "生态环境与生命关怀",
    "审美鉴赏与博雅技艺",
]


def _resolve_gen_ed_2020_division(major: str) -> tuple[str | None, list[str]]:
    """按 2020 版通识学部规则返回专业所属学部及其 3 个必选通识模块（各 2 学分）。"""
    if major in _SCIENCE_ENG_MAJORS:
        return (
            "理工学部",
            ["国学经典与中华文化", "数据科学与人工智能", "审美鉴赏与博雅技艺"],
        )
    if major in _HUMANITIES_SOC_MAJORS:
        return (
            "人文社科学部",
            ["国学经典与中华文化", "数据科学与人工智能", "科学探索与技术创新"],
        )
    return (None, ["国学经典与中华文化", "数据科学与人工智能"])


def _is_pass_fail_course(rec: StudentTranscript) -> bool:
    """判定是否为仅记录 P/通过/合格 的无绩点通过制课程（GPA 统计需剔除）。"""
    raw = (rec.score_raw or "").strip().upper()
    return (
        raw in _PASS_FAIL_RAW_SET
        and rec.score_num is None
        and (rec.grade_point is None or rec.grade_point == 0.0)
        and rec.is_passed == 1
    )


def _norm_course_title_key(name: str | None) -> str:
    """规范化课程名（去空白、统一括号并转小写），用于跨编码同名课比对。"""
    s = re.sub(r"\s+", "", (name or "").strip())
    return s.replace("（", "(").replace("）", ")").lower()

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
    """按培养方案版本对齐模块命名（2020 版专业平台/个性选修 vs 2024+ 专业基础/专业选修）。"""
    if not raw_mod:
        return None
    m = raw_mod
    # 若该版本基线未单列“非学位课程”，并入公共基础课以保持账目闭合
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
    """判定导入成绩单单行是否通过（百分制 ≥60 或非失败类等级文本）。"""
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
    """L2 归集规则：根据教务导出的课程性质与课程属性关键字映射目标模块。"""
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
    """L3 归集规则：按课程编码第 4–5 位类别前缀（如 GS/ZP/ZH/ZX/TG）映射模块。"""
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


def _lookup_manual_override(
    overrides: dict[str, str],
    ccode: str | None,
    cname: str,
    credit: float,
) -> str | None:
    """按课程编码、课程名|学分（兼容 2 与 2.0）及课程名查找手动归属模块。"""
    if not overrides:
        return None
    candidates: list[str] = []
    if ccode:
        candidates.append(ccode.upper())
    candidates.extend([f"{cname}|{credit}", f"{cname}|{credit:g}", cname])
    for key in candidates:
        val = overrides.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _score_rank_tuple(rec: StudentTranscript, idx: int) -> tuple[int, float, str, int]:
    """重修去重（`max_score` 策略）排序键：已通过优先 → 分数最高 → 学期较新 → 行号靠后。"""
    passed_flag = 1 if rec.is_passed else 0
    num = rec.score_num if rec.score_num is not None else (60.0 if rec.is_passed else 0.0)
    sem = rec.semester or ""
    return (passed_flag, num, sem, idx)


class CreditAggregator:
    """确定性学分归集引擎，提供 4 级模块映射、重修去重、守恒对账与缺口清单生成。"""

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
        commit: bool = True,
    ) -> list[StudentTranscript]:
        """按 4 级归集规则持久化学生成绩记录（覆盖同 `student_hash`+`major` 旧数据）。"""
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

            # 优先级 0：手动覆写（按课程编码、课程名|学分、课程名依次匹配，兼容 2 / 2.0）
            override_mod = _lookup_manual_override(overrides, ccode, cname, r.credit)
            if override_mod:
                module_code = override_mod
                match_method = "manual"
                match_score = 1.0
                match_status = "manual"
            else:
                # L1：同专业同年级精确课程编码匹配（若基线含非学位模块则先拦截军事技能/劳动等特例）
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
                        # 同编码落在多个模块时，借教务课程性质破平局；仍无法确定则标记 ambiguous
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

                # L2：教务导出的课程性质 + 课程属性关键字映射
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

                # L3：课程编码类别前缀规则（如 GS/ZP/ZH/ZX/TG）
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

                # L4：无编码兜底（同专业同年级内按课程名 + 学分归一化匹配）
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

        if commit:
            db.commit()
        else:
            db.flush()
        return inserted

    def summarize(
        self,
        db: Session,
        student_hash: str,
        *,
        grade: int | None,
        major: str | None = None,
        manual_overrides: dict[str, str] | None = None,
        commit: bool = True,
    ) -> CreditAnalyzeResponse:
        """汇总分模块学分、GPA/学期统计、重修补考记录并执行 §6.4.1 守恒对账硬校验。"""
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

        # 若请求携带手动模块覆写，即时更新已落库记录的归集结果（兼容 2 / 2.0）
        if manual_overrides:
            for rec in records:
                chosen = _lookup_manual_override(
                    manual_overrides, rec.course_code_raw, rec.course_name_raw, rec.credit
                )
                if chosen:
                    rec.module_code = chosen
                    rec.match_method = "manual"
                    rec.match_status = "manual"
            if commit:
                db.commit()

        raw_total_credit = round(sum(r.credit for r in records), 2)

        # 按归一化课程标识分组，为重修/补考去重做准备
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
        failed_courses: list[dict[str, Any]] = []
        retake_makeup_courses: list[dict[str, Any]] = []
        gen_ed_groups: dict[str, dict[str, Any]] = {}
        gpa_num_sum = 0.0
        gpa_cred_sum = 0.0
        score_num_sum = 0.0
        score_cred_sum = 0.0
        graded_cnt = 0
        passed_cnt = 0
        failed_cnt = 0
        retake_passed_cnt = 0
        sem_stats: dict[str, dict[str, Any]] = {}
        ranked_for_hl: list[dict[str, Any]] = []

        normalizer = CourseNormalizer(db=db, settings=self.settings)

        winners: list[tuple[list[tuple[int, StudentTranscript]], int, StudentTranscript]] = []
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
            winners.append((items, winner_idx, winner))

        has_any_gp = any(
            not _is_pass_fail_course(w) and w.grade_point is not None
            for _, _, w in winners
        )

        for items, winner_idx, winner in winners:

            had_prior_fail = False
            # Account for non-winner duplicates
            for idx, rec in items:
                if idx == winner_idx:
                    continue
                if not rec.is_passed:
                    failed_excluded += rec.credit
                    had_prior_fail = True
                else:
                    retake_dedup += rec.credit

            # 同时识别“前序挂科后重修通过”的多行记录与“补重学期/考试性质标注”的单行重修/补考记录
            is_rm_winner = had_prior_fail or _is_retake_or_makeup(winner)
            if winner.is_passed:
                passed_cnt += 1
                if is_rm_winner:
                    retake_passed_cnt += 1
            else:
                failed_cnt += 1

            if is_rm_winner:
                rm_entry: dict[str, Any] = {
                    "course_code": winner.course_code_norm or winner.course_code_raw,
                    "course_name": winner.course_name_raw,
                    "credit": winner.credit,
                    "score_raw": winner.score_raw,
                    "grade_point": winner.grade_point,
                    "semester": winner.semester,
                    "exam_nature": winner.exam_nature or ("重修" if had_prior_fail else None),
                    "retake_semester": winner.retake_semester,
                    "module_code": winner.module_code,
                    "is_passed": bool(winner.is_passed),
                }
                if winner.course_name_norm and winner.course_name_norm != winner.course_name_raw:
                    rm_entry["plan_name"] = winner.course_name_norm
                retake_makeup_courses.append(rm_entry)

            is_pf = _is_pass_fail_course(winner)
            gp_val = winner.grade_point
            if not is_pf and (gp_val is not None or winner.score_num is not None or not winner.is_passed):
                # 未提供绩点时绝不将已通过课程按 0.0 计入 GPA；仅当成绩单存在真实绩点数据时才把挂科按 0.0 计入分母
                include_in_gpa = gp_val is not None or (not winner.is_passed and has_any_gp)
                eff_gp: float | None = (
                    float(gp_val) if gp_val is not None else (0.0 if include_in_gpa else None)
                )
                graded_cnt += 1
                sem_key = (winner.semester or "未标注学期").strip()
                sb = sem_stats.setdefault(
                    sem_key,
                    {"semester": sem_key, "gpa_num": 0.0, "gpa_credits": 0.0, "earned_credits": 0.0, "course_count": 0},
                )
                if include_in_gpa and eff_gp is not None:
                    gpa_num_sum += winner.credit * eff_gp
                    gpa_cred_sum += winner.credit
                    sb["gpa_num"] += winner.credit * eff_gp
                    sb["gpa_credits"] += winner.credit
                if winner.is_passed:
                    sb["earned_credits"] += winner.credit
                sb["course_count"] += 1
                if winner.score_num is not None:
                    score_num_sum += winner.credit * float(winner.score_num)
                    score_cred_sum += winner.credit
                ranked_for_hl.append(
                    {
                        "course_code": winner.course_code_norm or winner.course_code_raw,
                        "course_name": winner.course_name_norm or winner.course_name_raw,
                        "credit": winner.credit,
                        "score_raw": winner.score_raw,
                        "score_num": winner.score_num,
                        "grade_point": eff_gp,
                        "semester": winner.semester,
                        "is_passed": bool(winner.is_passed),
                    }
                )
            elif winner.is_passed:
                sem_key = (winner.semester or "未标注学期").strip()
                sb = sem_stats.setdefault(
                    sem_key,
                    {"semester": sem_key, "gpa_num": 0.0, "gpa_credits": 0.0, "earned_credits": 0.0, "course_count": 0},
                )
                sb["earned_credits"] += winner.credit
                sb["course_count"] += 1

            # Account for winner
            if not winner.is_passed:
                failed_excluded += winner.credit
                fc_entry: dict[str, Any] = {
                    "course_code": winner.course_code_norm or winner.course_code_raw,
                    "course_name": winner.course_name_raw,
                    "credit": winner.credit,
                    "score_raw": winner.score_raw,
                    "semester": winner.semester,
                    "exam_nature": winner.exam_nature,
                    "retake_semester": winner.retake_semester,
                    "module_code": winner.module_code,
                    "gen_ed_category": winner.gen_ed_category,
                }
                if winner.course_name_norm and winner.course_name_norm != winner.course_name_raw:
                    fc_entry["plan_name"] = winner.course_name_norm
                failed_courses.append(fc_entry)
                continue

            if winner.module_code == "通识教育课":
                cat = (winner.gen_ed_category or "未标注类别").strip()
                gb = gen_ed_groups.setdefault(
                    cat, {"category": cat, "earned_credit": 0.0, "courses": []}
                )
                gb["earned_credit"] = round(gb["earned_credit"] + winner.credit, 2)
                gb["courses"].append(
                    {
                        "course_code": winner.course_code_norm or winner.course_code_raw,
                        "course_name": winner.course_name_norm or winner.course_name_raw,
                        "credit": winner.credit,
                        "score_raw": winner.score_raw,
                        "semester": winner.semester,
                    }
                )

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

        # §6.4.1 守恒对账硬校验：
        # 1) 已归集 + 未归集 + 重修去重 + 挂科剔除 == 原始导入总学分
        # 2) 各模块已修学分之和 == matched_earned
        # 任一误差 ≥0.01 即记审计日志并抛 500 阻断输出，杜绝账面失真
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
            db.rollback()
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

        by_semester_out = [
            {
                "semester": s["semester"],
                "weighted_gpa": round(s["gpa_num"] / s["gpa_credits"], 3)
                if s["gpa_credits"] > 0
                else None,
                "gpa_credits": round(s["gpa_credits"], 1),
                "earned_credits": round(s["earned_credits"], 1),
                "course_count": s["course_count"],
            }
            for s in sorted(sem_stats.values(), key=lambda x: _semester_sort_key(x["semester"]))
        ]
        graded_sems = [s for s in by_semester_out if s["weighted_gpa"] is not None]
        best_semester = max(graded_sems, key=lambda s: s["weighted_gpa"]) if graded_sems else None
        worst_semester = min(graded_sems, key=lambda s: s["weighted_gpa"]) if graded_sems else None
        gpa_credits_note = (
            "计入绩点学分已剔除 P/通过制无绩点课程，且未通过课程按 0 绩点计入分母，因此计入绩点学分可能高于已获得学分。"
        )
        highest_courses = sorted(
            [c for c in ranked_for_hl if c["is_passed"]],
            key=lambda c: (
                c["score_num"] if c["score_num"] is not None else -1.0,
                c["grade_point"] if c["grade_point"] is not None else -1.0,
            ),
            reverse=True,
        )[:5]
        lowest_passed_courses = sorted(
            [c for c in ranked_for_hl if c["is_passed"]],
            key=lambda c: (
                c["score_num"] if c["score_num"] is not None else 999.0,
                c["grade_point"] if c["grade_point"] is not None else 999.0,
            ),
        )[:5]
        gpa_summary = GpaSummary(
            weighted_gpa=round(gpa_num_sum / gpa_cred_sum, 3) if gpa_cred_sum > 0 else None,
            weighted_avg_score=round(score_num_sum / score_cred_sum, 2) if score_cred_sum > 0 else None,
            gpa_credits=round(gpa_cred_sum, 1),
            graded_course_count=graded_cnt,
            passed_course_count=passed_cnt,
            failed_course_count=failed_cnt,
            retake_passed_count=retake_passed_cnt,
            by_semester=by_semester_out,
            best_semester=best_semester,
            worst_semester=worst_semester,
            gpa_credits_note=gpa_credits_note,
            highest_courses=highest_courses,
            lowest_passed_courses=lowest_passed_courses,
        )
        gen_ed_breakdown = list(gen_ed_groups.values())
        baselined_mods = [m for m in modules_out if m.required_credit is not None]
        if baselined_mods:
            total_required: float | None = round(
                sum(float(m.required_credit or 0.0) for m in baselined_mods), 1
            )
            total_module_gap: float | None = round(
                sum(max(0.0, float(m.gap)) for m in baselined_mods if m.gap is not None), 1
            )
            total_net_diff: float | None = round(
                max(0.0, total_required - round(matched_earned, 1)), 1
            )
            excess_note = (
                "由于某模块超修的学分通常不可跨模块抵扣其他模块缺口，"
                "未修满模块缺口合计可能大于「总要求学分 − 已归集学分」的净差值。"
            )
            if baseline_missing:
                total_gap_note = (
                    f"总要求学分 {total_required:g} 为已建档模块要求学分之和（不含未建档模块：{', '.join(baseline_missing)}）。"
                    + excess_note
                )
            else:
                total_gap_note = (
                    f"总要求学分 {total_required:g} 为全部已建档模块（含非学位学分）要求学分之和。"
                    + excess_note
                )
        else:
            total_required = None
            total_module_gap = None
            total_net_diff = None
            total_gap_note = "暂无已建档模块要求学分，暂不计算总缺口。"

        return CreditAnalyzeResponse(
            student_hash=student_hash,
            major=target_major,
            grade=grade,
            total_earned=round(matched_earned, 1),
            total_required=total_required,
            total_module_gap=total_module_gap,
            total_net_diff=total_net_diff,
            total_gap_note=total_gap_note,
            modules=modules_out,
            baseline_missing=baseline_missing,
            ambiguous=ambiguous_list,
            unmatched=unmatched_list,
            gpa_summary=gpa_summary,
            failed_courses=failed_courses,
            retake_makeup_courses=retake_makeup_courses,
            gen_ed_breakdown=gen_ed_breakdown,
            reconciliation=reconciliation,
            warnings=warnings,
            disclaimer=MANDATORY_DISCLAIMER,
        )

    def build_chat_profile(
        self,
        db: Session,
        student_hash: str,
        *,
        grade: int | None,
        major: str | None = None,
        question: str = "",
    ) -> dict[str, Any]:
        """构建供个性化问答使用的确定性学业画像（已修/未修/跨编码同名课/2020与2024通识规则）。"""
        target_major = major or self.settings.default_major
        summary = self.summarize(db, student_hash, grade=grade, major=target_major)
        records = (
            db.query(StudentTranscript)
            .filter(
                StudentTranscript.student_hash == student_hash,
                StudentTranscript.major == target_major,
            )
            .order_by(StudentTranscript.id.asc())
            .all()
        )
        grouped: dict[str, list[tuple[int, StudentTranscript]]] = {}
        for idx, rec in enumerate(records):
            gkey = (rec.course_code_norm or rec.course_code_raw or rec.course_name_raw).strip().upper()
            grouped.setdefault(gkey, []).append((idx, rec))

        taken_by_mod: dict[str, list[dict[str, Any]]] = {}
        taken_codes: set[str] = set()
        taken_names: set[str] = set()
        taken_by_title: dict[str, dict[str, Any]] = {}
        all_winners: list[StudentTranscript] = []
        for _gkey, items in grouped.items():
            if self.settings.dedup_policy == "latest":
                _, winner = max(
                    items, key=lambda x: ((1 if x[1].is_passed else 0), x[1].semester or "", x[0])
                )
            elif self.settings.dedup_policy == "passed_first":
                _, winner = max(items, key=lambda x: (1 if x[1].is_passed else 0, x[0]))
            else:
                _, winner = max(items, key=lambda x: _score_rank_tuple(x[1], x[0]))

            all_winners.append(winner)
            if not winner.is_passed:
                continue
            ccode = (winner.course_code_norm or winner.course_code_raw or "").upper()
            raw_name = winner.course_name_raw
            norm_name = winner.course_name_norm or raw_name
            if ccode:
                taken_codes.add(ccode)
            raw_key = _norm_course_title_key(raw_name)
            norm_key = _norm_course_title_key(norm_name)
            taken_names.add(raw_key)
            taken_names.add(norm_key)
            mod_key = winner.module_code or "未归集模块"
            title_info = {
                "code": ccode or None,
                "name": raw_name,
                "credit": winner.credit,
                "score": winner.score_raw,
                "module": mod_key,
            }
            taken_by_title.setdefault(raw_key, title_info)
            taken_by_title.setdefault(norm_key, title_info)

            item_dict: dict[str, Any] = {
                "code": ccode or None,
                "name": raw_name,
                "credit": winner.credit,
                "score": winner.score_raw,
                "gp": winner.grade_point,
                "sem": winner.semester,
            }
            if norm_name and norm_name != raw_name:
                item_dict["plan_name"] = norm_name
            if winner.exam_nature and winner.exam_nature != "正常考试":
                item_dict["exam_nature"] = winner.exam_nature
            if winner.retake_semester:
                item_dict["retake_sem"] = winner.retake_semester
            if winner.gen_ed_category:
                item_dict["gen_ed_cat"] = winner.gen_ed_category
            taken_by_mod.setdefault(mod_key, []).append(item_dict)

        missing_by_mod: dict[str, dict[str, Any]] = {}
        out_of_plan_courses: list[dict[str, Any]] = []
        if grade is not None:
            all_courses = (
                db.query(Course)
                .filter(Course.major == target_major, Course.grade == grade)
                .all()
            )
            plan_codes = {c.course_code.upper() for c in all_courses if c.course_code}
            plan_titles = {_norm_course_title_key(c.course_name_std) for c in all_courses if c.course_name_std}
            for w in all_winners:
                if (w.module_code or "") not in _PROFESSIONAL_MODULES:
                    continue
                wcode = (w.course_code_raw or "").upper()
                wtitle = _norm_course_title_key(w.course_name_raw)
                if wcode and wcode not in plan_codes and wtitle not in plan_titles:
                    out_of_plan_courses.append(
                        {
                            "code": wcode,
                            "name": w.course_name_raw,
                            "credit": w.credit,
                            "score": w.score_raw,
                            "module_code": w.module_code,
                            "is_passed": bool(w.is_passed),
                            "note": f"该课程未在{target_major}{grade}版培养方案课程表中收录（可能属后续修订版本开课，以教务口径为准）",
                        }
                    )

            has_non_deg = any(m.module_code == "非学位课程" for m in summary.modules)
            mod_by_code = {m.module_code: m for m in summary.modules}
            q_lower = question or ""

            courses_by_mod: dict[str, list[Course]] = {}
            for c in all_courses:
                resolved = _resolve_target_module(c.module_code, grade, has_non_deg) or c.module_code or "其他"
                courses_by_mod.setdefault(resolved, []).append(c)

            for mcode, pool in courses_by_mod.items():
                mod_item = mod_by_code.get(mcode)
                has_gap = mod_item is not None and (mod_item.gap is None or mod_item.gap > 0)
                mentioned = (mcode in q_lower) or (
                    mod_item is not None and mod_item.module_name in q_lower
                ) or (
                    any(k in q_lower for k in ("必修", "还需修", "还要修", "没修", "未修", "缺哪些", "缺什么", "缺口", "分析"))
                )
                if not has_gap and not mentioned:
                    continue
                unpassed_req: list[dict[str, Any]] = []
                unpassed_elec: list[dict[str, Any]] = []
                cross_module_matched: list[dict[str, Any]] = []
                for c in pool:
                    code_up = c.course_code.upper()
                    tkey = _norm_course_title_key(c.course_name_std)
                    if code_up in taken_codes:
                        continue
                    if tkey in taken_by_title:
                        hit = taken_by_title[tkey]
                        # 跨编码同名课：编码不同但课程名相同且归入另一模块，单独提示以解释两模块账面差额
                        if hit["module"] != mcode:
                            cross_module_matched.append(
                                {
                                    "plan_code": code_up,
                                    "plan_name": c.course_name_std,
                                    "plan_credit": c.credit,
                                    "plan_module": mcode,
                                    "taken_code": hit["code"],
                                    "taken_name": hit["name"],
                                    "taken_credit": hit["credit"],
                                    "taken_module": hit["module"],
                                    "taken_score": hit["score"],
                                    "note": (
                                        f"培养方案中列于{mcode}（{code_up}，{c.credit}学分），"
                                        f"学生实际按{hit['code']}（{hit['credit']}学分，{hit['score']}分）归入{hit['module']}修读通过；"
                                        "可解释两模块学分账面差额，是否等价替代以教务审核为准。"
                                    ),
                                }
                            )
                        continue
                    # 模块已修满无缺口时跳过方案中缺失学分值的占位行，避免干扰未修提示
                    if c.credit is None and mod_item is not None and mod_item.gap is not None and mod_item.gap <= 0:
                        continue
                    is_req = (c.course_type == "必修") or (
                        mcode in _REQUIRED_DEFAULT_MODULES and c.course_type != "选修"
                    )
                    entry = {
                        "code": code_up,
                        "name": c.course_name_std,
                        "credit": c.credit,
                        "open_sem": c.open_semester,
                        "prereq": c.prerequisites,
                    }
                    if is_req:
                        unpassed_req.append(entry)
                    else:
                        unpassed_elec.append(entry)

                if unpassed_req or unpassed_elec or cross_module_matched:
                    mod_missing_entry: dict[str, Any] = {
                        "missing_required": unpassed_req,
                        "elective_pool_unpassed_count": len(unpassed_elec),
                        "elective_pool_sample": unpassed_elec[:25],
                        "note": "elective_pool_sample 为选修池候选课程，按需选修补足缺口，非全部必修",
                    }
                    if cross_module_matched:
                        mod_missing_entry["cross_module_matched"] = cross_module_matched
                    missing_by_mod[mcode] = mod_missing_entry

        s_dict = summary.model_dump()
        gpa_chat = dict(s_dict["gpa_summary"] or {})
        raw_sems = list(gpa_chat.get("by_semester") or [])
        clean_sems = [
            {
                **s,
                "weighted_gpa": (
                    s["weighted_gpa"]
                    if s.get("weighted_gpa") is not None
                    else "无评分课（仅P/通过制）"
                ),
            }
            for s in raw_sems
        ]
        ranked_sems = sorted(
            [s for s in raw_sems if s.get("weighted_gpa") is not None],
            key=lambda s: float(s["weighted_gpa"]),
            reverse=True,
        ) + [
            {**s, "weighted_gpa": "无评分课（仅P/通过制）"}
            for s in raw_sems
            if s.get("weighted_gpa") is None
        ]
        gpa_chat["by_semester"] = clean_sems
        gpa_chat["by_semester_ranked_by_gpa"] = ranked_sems

        # 确定性通识类别对齐：
        # - 2020版：依据全校《原则意见》附件1学部规则（7 模块至少跨 4 模块修满 10 学分：学部必选 3 模块各 2 学分 + 其余 4 模块任选 4 学分）
        # - 2024+版：直接读取各专业 5.2 通识教育表格的全部 table_row 切片判定必选/可不选
        gen_ed_mod = next((m for m in summary.modules if m.module_code == "通识教育课"), None)
        plan_categories: list[dict[str, Any]] = []
        passed_cats: list[dict[str, Any]] = []
        passed_mandatory_cats: list[dict[str, Any]] = []
        missing_req_cats: list[dict[str, Any]] = []
        extra_passed_cats: list[dict[str, Any]] = []
        matched_passed_labels: set[str] = set()
        division_label: str | None = None
        elective_pool_status: dict[str, Any] | None = None
        rule_note = ""

        if grade == 2020:
            division_label, mandatory_names = _resolve_gen_ed_2020_division(target_major)
            elective_names = [m for m in _GEN_ED_2020_ALL if m not in mandatory_names]
            for cname in _GEN_ED_2020_ALL:
                is_mand = cname in mandatory_names
                plan_categories.append(
                    {
                        "category": cname,
                        "requirement": "必选2学分" if is_mand else "其余任选模块（合计修满4学分）",
                        "required_credit": 2.0 if is_mand else None,
                        "is_optional": not is_mand,
                    }
                )

            passed_elec_cats: list[dict[str, Any]] = []
            remaining_elec_cats: list[str] = []
            for cname in _GEN_ED_2020_ALL:
                hit_items = [
                    g for g in s_dict["gen_ed_breakdown"]
                    if cname in (g.get("category") or "") or (g.get("category") or "") in cname
                ]
                is_mand = cname in mandatory_names
                if hit_items:
                    for h in hit_items:
                        matched_passed_labels.add(h.get("category") or "")
                    entry = {
                        "category": cname,
                        "earned_credit": round(
                            sum(float(h.get("earned_credit") or 0) for h in hit_items), 2
                        ),
                        "courses": [c for h in hit_items for c in h.get("courses", [])],
                    }
                    passed_cats.append(entry)
                    if is_mand:
                        passed_mandatory_cats.append(entry)
                    else:
                        passed_elec_cats.append(entry)
                else:
                    if is_mand:
                        missing_req_cats.append(
                            {
                                "category": cname,
                                "requirement": "必选2学分",
                                "required_credit": 2.0,
                                "is_optional": False,
                            }
                        )
                    else:
                        remaining_elec_cats.append(cname)

            extra_passed_cats = [
                g for g in s_dict["gen_ed_breakdown"]
                if (g.get("category") or "") not in matched_passed_labels
            ]
            elec_earned = round(
                sum(float(x["earned_credit"]) for x in passed_elec_cats)
                + sum(float(x.get("earned_credit") or 0) for x in extra_passed_cats),
                2,
            )
            elec_req = round(max(0.0, 10.0 - 2.0 * len(mandatory_names)), 1)
            elective_pool_status = {
                "required_credit": elec_req,
                "earned_credit": elec_earned,
                "gap": round(max(0.0, elec_req - elec_earned), 1),
                "passed_elective_categories": passed_elec_cats,
                "remaining_elective_categories": remaining_elec_cats,
            }
            div_txt = division_label or "本专业"
            rule_note = (
                f"依据南昌大学2020版《原则意见》附件1备注：通识教育共7个模块，至少跨4个模块修满10学分。"
                f"{target_major}属{div_txt}，必选{'、'.join(mandatory_names)}（各2学分，共{2 * len(mandatory_names)}学分）；"
                f"其余4个模块（{'、'.join(elective_names)}）任选修满{elec_req:g}学分即可。"
                "专业正文5.2表所列5行为指导性推荐模块，判断必修与任选时以此备注口径为准。"
            )
        elif grade is not None:
            ge_chunks = (
                db.query(Chunk)
                .filter(
                    Chunk.major == target_major,
                    Chunk.grade == grade,
                    Chunk.chunk_type == "table_row",
                    Chunk.module_code == "通识教育课",
                )
                .order_by(Chunk.row_no.asc(), Chunk.id.asc())
                .all()
            )
            for gc in ge_chunks:
                cat_name = ""
                req_text = ""
                if gc.structured_json:
                    try:
                        sj = json.loads(gc.structured_json)
                        if isinstance(sj, dict):
                            cat_name = str(sj.get("模块") or sj.get("类别") or "").strip()
                            req_text = str(sj.get("选修要求") or sj.get("要求") or "").strip()
                    except json.JSONDecodeError:
                        pass
                if not cat_name:
                    m_cat = re.search(r"模块[：:]\s*([^；。\n]+)", gc.text or "")
                    if m_cat:
                        cat_name = m_cat.group(1).strip()
                if not req_text:
                    m_req = re.search(r"选修要求[：:]\s*([^。\n]+)", gc.text or "")
                    if m_req:
                        req_text = m_req.group(1).strip()
                if not cat_name:
                    continue
                is_opt = ("可不选" in req_text) or ("选修若干" in req_text)
                m_cr = re.search(r"(\d+(?:\.\d+)?)\s*学分", req_text)
                plan_categories.append(
                    {
                        "category": cat_name,
                        "requirement": req_text or "见培养方案",
                        "required_credit": float(m_cr.group(1)) if m_cr else None,
                        "is_optional": is_opt,
                    }
                )

            for pc in plan_categories:
                cname = pc["category"]
                hit_items = [
                    g for g in s_dict["gen_ed_breakdown"]
                    if cname in (g.get("category") or "") or (g.get("category") or "") in cname
                ]
                if hit_items:
                    for h in hit_items:
                        matched_passed_labels.add(h.get("category") or "")
                    entry = {
                        "category": cname,
                        "earned_credit": round(
                            sum(float(h.get("earned_credit") or 0) for h in hit_items), 2
                        ),
                        "courses": [c for h in hit_items for c in h.get("courses", [])],
                    }
                    passed_cats.append(entry)
                    if not pc["is_optional"]:
                        passed_mandatory_cats.append(entry)
                elif not pc["is_optional"]:
                    missing_req_cats.append(pc)

            extra_passed_cats = [
                g for g in s_dict["gen_ed_breakdown"]
                if (g.get("category") or "") not in matched_passed_labels
            ]
            rule_note = f"依据{target_major}{grade}版培养方案5.2通识教育模块课程表，必选5个子模块各2学分，其余2个子模块选修若干（可不选）。"

        failed_ge = [
            f for f in s_dict["failed_courses"]
            if f.get("module_code") == "通识教育课" or f.get("gen_ed_category")
        ]
        gen_ed_analysis = {
            "division": division_label,
            "rule_note": rule_note,
            "required_total_credit": gen_ed_mod.required_credit if gen_ed_mod else None,
            "earned_credit": gen_ed_mod.earned_credit if gen_ed_mod else 0.0,
            "gap": gen_ed_mod.gap if gen_ed_mod else None,
            "distinct_passed_module_count": len(passed_cats) + len(extra_passed_cats),
            "plan_categories": plan_categories,
            "passed_categories": passed_cats,
            "passed_mandatory_categories": passed_mandatory_cats,
            "elective_pool_status": elective_pool_status,
            "extra_passed_categories": extra_passed_cats,
            "failed_categories": [
                {
                    "course_name": f.get("course_name"),
                    "category": f.get("gen_ed_category"),
                    "score": f.get("score_raw"),
                    "note": "未通过课程不计入已通过类别",
                }
                for f in failed_ge
            ],
            "missing_required_categories": missing_req_cats,
        }

        return {
            "major": s_dict["major"],
            "grade": s_dict["grade"],
            "total_earned": s_dict["total_earned"],
            "total_required": s_dict["total_required"],
            "total_module_gap": s_dict["total_module_gap"],
            "total_net_diff": s_dict["total_net_diff"],
            "total_gap_note": s_dict["total_gap_note"],
            "modules": s_dict["modules"],
            "gpa_summary": gpa_chat,
            "failed_courses": s_dict["failed_courses"],
            "retake_makeup_courses": s_dict["retake_makeup_courses"],
            "out_of_plan_courses": out_of_plan_courses,
            "gen_ed_breakdown": s_dict["gen_ed_breakdown"],
            "gen_ed_analysis": gen_ed_analysis,
            "taken_courses_by_module": taken_by_mod,
            "missing_courses_by_module": missing_by_mod,
            "warnings": s_dict["warnings"],
            "reconciliation": s_dict["reconciliation"],
            "disclaimer": s_dict["disclaimer"],
        }

    def gaps(
        self,
        db: Session,
        *,
        student_hash: str,
        grade: int,
        module_code: str,
        major: str | None = None,
    ) -> GapReportResponse:
        """查询指定模块的学分缺口，并列出培养方案选课池中尚未通过的课程候选。"""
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
        """读取学生最近一次导入的成绩明细及实时汇总结果，供前端页面恢复状态。"""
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
        """清空指定学生（及可选专业）已导入的全部成绩单记录，返回删除行数。"""
        q = db.query(StudentTranscript).filter(
            StudentTranscript.student_hash == student_hash
        )
        if major:
            q = q.filter(StudentTranscript.major == major)
        deleted = q.delete()
        db.commit()
        return int(deleted)
