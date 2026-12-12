"""CLI：seed / health 等管理命令。

用法：
    python -m app.cli seed            # 生成演示语料并入库
    python -m app.cli ask "数据结构几学分"  # 命令行问答（冒烟）
"""
from __future__ import annotations

import sys

from app.core.config import get_settings
from app.core.ingest import ingest_file
from app.db.models import get_session
from app.seed.seed_data import DEMO_DOC, build_demo_docx


def cmd_seed() -> None:
    from app.db.models import init_engine

    settings = get_settings()
    init_engine(settings.db_path)
    s = get_session()
    # 幂等：已存在则跳过
    from app.db.models import Document

    if s.query(Document).filter(Document.doc_code == DEMO_DOC["doc_code"]).first():
        print(f"语料 {DEMO_DOC['doc_code']} 已存在，跳过。")
        return

    tmp = settings.db_dir / "raw" / f"{DEMO_DOC['doc_code']}.docx"
    path = build_demo_docx(str(tmp))
    doc_id = ingest_file(
        s, path, DEMO_DOC["doc_code"], DEMO_DOC["title"],
        DEMO_DOC["major"], DEMO_DOC["grade"], DEMO_DOC["doc_type"],
    )
    print(f"已导入演示语料：document_id={doc_id}, doc_code={DEMO_DOC['doc_code']}")
    s.close()


def cmd_ask(question: str) -> None:
    from app.core.pipeline import QAPipeline

    settings = get_settings()
    from app.db.models import init_engine

    init_engine(settings.db_path)
    s = get_session()
    pipeline = QAPipeline(s)
    r = pipeline.answer(question, grade=2023)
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
    elif cmd == "ask":
        cmd_ask(" ".join(args[1:]))
    else:
        print(f"未知命令: {cmd}")


if __name__ == "__main__":
    main()
