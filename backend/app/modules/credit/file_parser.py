"""成绩单文件解析器：解析上传的 `.xlsx` 与 `.csv` 文件，显式拒绝 PDF/Word 等格式。

输入：上传文件名与原始字节内容。
输出：`list[PasteTranscriptRow]` 标准化成绩行列表；格式或必需列缺失时抛出 `AppError`。
上下游：由学分导入路由调用，输出交由 `CreditAggregator.import_transcript` 完成 4 级归集入库。
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterable, Sequence
from contextlib import closing
from pathlib import Path

from app.core.errors import AppError
from app.schemas.credit import PasteTranscriptRow

_ALLOWED_EXTS = {".xlsx", ".csv"}


def _to_float(val: str | float | int | None) -> float | None:
    """安全将单元格值转换为浮点数；空值或等级文本返回 None。"""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _map_header(headers: list[str]) -> dict[str, int]:
    """将教务表头列名模糊映射到标准字段索引（去除空白字符后匹配）。"""
    col_map: dict[str, int] = {}
    for idx, h in enumerate(headers):
        hs = re.sub(r"\s+", "", str(h or ""))
        if "序号" in hs:
            col_map["seq"] = idx
        elif "开课学期" in hs or hs == "学期":
            col_map["semester"] = idx
        elif "课程编号" in hs or "课程编码" in hs or "课程代码" in hs:
            col_map["course_code"] = idx
        elif "课程名称" in hs or hs == "课程名":
            col_map["course_name"] = idx
        elif "开课单位" in hs or "开课学院" in hs:
            col_map["department"] = idx
        elif hs == "学分":
            col_map["credit"] = idx
        elif "总学时" in hs or hs == "学时":
            col_map["hours"] = idx
        elif hs == "成绩" or "总评成绩" in hs:
            col_map["score_raw"] = idx
        elif "绩点" in hs:
            col_map["grade_point"] = idx
        elif "考试性质" in hs:
            col_map["exam_nature"] = idx
        elif "考核方式" in hs:
            col_map["exam_method"] = idx
        elif "课程属性" in hs:
            col_map["course_attr"] = idx
        elif "课程性质" in hs:
            col_map["course_nature"] = idx
    return col_map


def _rows_from_grid(grid: list[list[str]]) -> list[PasteTranscriptRow]:
    """校验必需列（课程名称、学分）并将二维文本矩阵转换为 `PasteTranscriptRow` 列表。"""
    if len(grid) < 2:
        raise AppError(
            code="EMPTY_TRANSCRIPT_FILE",
            message="成绩单文件为空或缺少表头行",
            status_code=422,
        )
    col_map = _map_header(grid[0])
    if "course_name" not in col_map or "credit" not in col_map:
        raise AppError(
            code="INVALID_TRANSCRIPT_COLUMNS",
            message="成绩单缺少必需列：「课程名称」和「学分」",
            status_code=422,
        )

    out: list[PasteTranscriptRow] = []

    def cell(row: list[str], key: str) -> str | None:
        idx = col_map.get(key)
        if idx is None or idx >= len(row):
            return None
        v = str(row[idx] or "").strip()
        return v if v else None

    for raw in grid[1:]:
        cname = cell(raw, "course_name")
        cred = _to_float(cell(raw, "credit"))
        if not cname and cred is None:
            continue
        if not cname or cred is None:
            raise AppError("INVALID_TRANSCRIPT_ROW", "成绩单中有课程名称或学分缺失，请检查后重试", 422)
        seq_s = cell(raw, "seq")
        score_raw = cell(raw, "score_raw")
        out.append(
            PasteTranscriptRow(
                seq=int(seq_s) if seq_s and seq_s.isdigit() else None,
                semester=cell(raw, "semester"),
                course_code=cell(raw, "course_code"),
                course_name=cname,
                department=cell(raw, "department"),
                credit=cred,
                hours=_to_float(cell(raw, "hours")),
                score_raw=score_raw,
                score_num=_to_float(score_raw),
                grade_point=_to_float(cell(raw, "grade_point")),
                exam_method=cell(raw, "exam_method"),
                exam_nature=cell(raw, "exam_nature"),
                course_attr=cell(raw, "course_attr"),
                course_nature=cell(raw, "course_nature"),
            )
        )
    if not out:
        raise AppError("EMPTY_TRANSCRIPT_FILE", "成绩单中没有有效课程", 422)
    return out


def parse_transcript_file(filename: str, content: bytes) -> list[PasteTranscriptRow]:
    """解析上传的 `.xlsx` 或 `.csv` 成绩单；显式拦截 PDF/Word 等不受支持的格式。"""
    ext = Path(filename).suffix.lower()
    if ext not in _ALLOWED_EXTS:
        raise AppError(
            code="UNSUPPORTED_TRANSCRIPT_FORMAT",
            message=f"仅支持教务网页复制粘贴或 Excel(.xlsx)/CSV(.csv) 成绩单，不支持 {ext or '未知'} 格式",
            status_code=422,
            detail={"filename": filename, "allowed": sorted(_ALLOWED_EXTS)},
        )

    if ext == ".csv":
        # 兼容 Windows 教务导出常见的 GB18030/GBK 以及带 BOM 的 UTF-8 编码
        text: str | None = None
        for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise AppError(
                code="CSV_DECODE_ERROR",
                message="无法解码 CSV 文件编码（请使用 UTF-8 或 GBK）",
                status_code=422,
            )
        try:
            reader = csv.reader(io.StringIO(text), strict=True)
            return _rows_from_grid(_bounded_grid(reader))
        except csv.Error as exc:
            raise AppError("INVALID_CSV", "CSV 格式错误", 422) from exc

    # Excel 读取：只读模式且 data_only=True 取公式计算后的缓存值，先校验解压总大小防炸弹
    import openpyxl

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 32 * 1024 * 1024:
                raise AppError("FILE_TOO_LARGE", "工作簿解压后超过 32 MB", 413)
        with closing(openpyxl.load_workbook(
            io.BytesIO(content), read_only=True, data_only=True, keep_links=False
        )) as wb:
            ws = wb.active
            if (ws.max_column or 0) > 128 or (ws.max_row or 0) > 10001:
                raise AppError("FILE_TOO_LARGE", "成绩单最多支持 10000 门课程和 128 列", 413)
            grid = _bounded_grid(ws.iter_rows(values_only=True))
    except AppError:
        raise
    except Exception as exc:
        raise AppError("INVALID_XLSX", "无法读取 Excel 工作簿，请检查文件格式", 422) from exc
    return _rows_from_grid(grid)


def _bounded_grid(rows: Iterable[Sequence[object]]) -> list[list[str]]:
    grid: list[list[str]] = []
    for i, row in enumerate(rows):
        if i >= 10001 or len(row) > 128:
            raise AppError("FILE_TOO_LARGE", "成绩单最多支持 10000 门课程和 128 列", 413)
        vals = [str(v).strip() if v is not None else "" for v in row]
        if any(vals):
            grid.append(vals)
    return grid
