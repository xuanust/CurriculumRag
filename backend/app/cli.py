"""CLI：seed / ingest-plans / ask 等管理命令。

用法：
    python -m app.cli seed                # 生成演示语料并入库
    python -m app.cli ingest-plans        # 入库 docs/ 下两版培养方案
    python -m app.cli ask "数据结构几学分"  # 命令行问答（冒烟）
"""
from __future__ import annotations

import sys

from app.core.config import get_settings
from app.core.ingest import ingest_file
from app.db.models import get_session
from app.seed.seed_data import DEMO_DOC, build_demo_docx

PLANS = [
    {
        "path": "../docs/软件学院2024培养方案.pdf",
        "doc_code": "SE-PLAN-2024",
        "title": "软件工程专业培养方案（2024 版）",
        "major": "软件工程",
        "grade": 2024,
        "doc_type": "plan",
    },
    {
        "path": "../docs/软件学院2020培养方案.pdf",
        "doc_code": "SE-PLAN-2020",
        "title": "软件工程专业培养方案（2020 版）",
        "major": "软件工程",
        "grade": 2020,
        "doc_type": "plan",
        "legacy": True,
    },
]


def _init() -> object:
    from app.db.models import init_engine

    settings = get_settings()
    init_engine(settings.db_path)
    return get_session()


def cmd_seed() -> None:
    s = _init()
    from app.db.models import Document

    if s.query(Document).filter(Document.doc_code == DEMO_DOC["doc_code"]).first():
        print(f"语料 {DEMO_DOC['doc_code']} 已存在，跳过。")
        s.close()
        return

    settings = get_settings()
    tmp = settings.db_dir / "raw" / f"{DEMO_DOC['doc_code']}.docx"
    path = build_demo_docx(str(tmp))
    doc_id = ingest_file(
        s, path, DEMO_DOC["doc_code"], DEMO_DOC["title"],
        DEMO_DOC["major"], DEMO_DOC["grade"], DEMO_DOC["doc_type"],
    )
    print(f"已导入演示语料：document_id={doc_id}")
    s.close()


def cmd_ingest_plans() -> None:
    import os

    s = _init()
    for plan in PLANS:
        path = plan["path"]
        if not os.path.exists(path):
            print(f"跳过（不存在）：{path}")
            continue
        doc_id = ingest_file(
            s, path, plan["doc_code"], plan["title"], plan["major"],
            plan["grade"], plan["doc_type"], legacy=plan.get("legacy"),
        )
        print(f"已入库：{plan['doc_code']} (grade={plan['grade']}, document_id={doc_id})")
    s.close()


def cmd_ask(question: str) -> None:
    from app.core.pipeline import QAPipeline

    s = _init()
    pipeline = QAPipeline(s)
    # 年级：从问题推断，缺省用库中最新的年级
    import re

    m = re.search(r"(20\d{2})\s*级", question)
    grade = int(m.group(1)) if m else None
    r = pipeline.answer(question, grade=grade)
    print(f"[{r.status}] intent={r.intent} grade={r.grade}")
    print(r.text)
    if r.citations:
        print("\n--- 引用 ---")
        for c in r.citations:
            print(f"[{c['index']}] {c['doc_code']} 第{c['page_no']}页 {c['snippet'][:60]}")
    s.close()


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    cmd = args[0]
    if cmd == "seed":
        cmd_seed()
    elif cmd == "ingest-plans":
        cmd_ingest_plans()
    elif cmd == "ask":
        cmd_ask(" ".join(args[1:]))
    else:
        print(f"未知命令: {cmd}")


if __name__ == "__main__":
    main()
