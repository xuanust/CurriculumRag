"""演示语料：生成一份 2023 级软件工程培养方案（docx），供 seed 导入。

数据为演示占位，非真实培养方案；用于验证解析→切块→检索→问答闭环。
"""
from __future__ import annotations

from pathlib import Path

from docx import Document as DocxDocument


DEMO_DOC = {
    "doc_code": "SE-PLAN-2023",
    "title": "软件工程专业本科培养方案（2023 级）",
    "major": "软件工程",
    "grade": 2023,
    "doc_type": "plan",
}


def build_demo_docx(out_path: str) -> str:
    doc = DocxDocument()
    doc.add_heading("软件工程专业本科培养方案（2023 级）", level=0)
    doc.add_heading("一、培养目标", level=1)
    doc.add_paragraph(
        "本专业培养适应国家信息化建设需要，掌握软件工程基本理论、方法与工具，"
        "具备系统分析、设计、开发与项目管理能力的高素质应用型人才。"
    )
    doc.add_heading("二、毕业要求", level=1)
    doc.add_paragraph("学生须修满培养方案规定的学分，完成毕业论文（设计）并通过答辩。")
    doc.add_paragraph("毕业总学分要求为 160 学分。")
    doc.add_heading("三、课程体系及学分比例", level=1)
    doc.add_paragraph("下表为各模块课程设置及学分（示例）。")

    headers = ["课程名称", "课程编号", "学分", "课程模块", "开课学期", "总学时"]
    rows = [
        ["高等数学（一）", "00010001", "5", "公共基础", "1", "80"],
        ["大学英语（一）", "00010002", "4", "公共基础", "1", "64"],
        ["程序设计基础", "02030001", "4", "学科基础", "1", "64"],
        ["面向对象程序设计(Java)", "02030002", "4", "学科基础", "2", "64"],
        ["数据结构与算法", "02030003", "4", "专业核心", "3", "64"],
        ["计算机网络", "02030004", "3.5", "专业核心", "4", "56"],
        ["操作系统", "02030005", "4", "专业核心", "5", "64"],
        ["软件工程导论", "02030006", "2", "专业核心", "3", "32"],
        ["数据库系统原理", "02030007", "3", "专业核心", "4", "48"],
        ["软件测试", "02030008", "2", "专业选修", "6", "32"],
        ["人工智能导论", "02030009", "2", "专业选修", "5", "32"],
        ["小计", "", "41.5", "专业教育", "", ""],
    ]

    table = doc.add_table(rows=1, cols=len(headers))
    hdr = table.rows[0].cells
    for i, h in enumerate(headers):
        hdr[i].text = h
    for r in rows:
        cells = table.add_row().cells
        for i, v in enumerate(r):
            cells[i].text = v

    doc.add_heading("四、说明", level=1)
    doc.add_paragraph("课程表中的「小计」行为该表所列课程学分之和，不作为毕业要求学分的依据。")

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    return out_path
