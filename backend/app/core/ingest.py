"""文档摄入：上传文件 → 解析 → 入库 blocks/chunks → 建索引。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.db.models import Block, Chunk, Document
from app.modules.chunker.chunker import chunk_blocks
from app.modules.parser.parser import parse_document
from app.modules.parser.legacy_repair import is_legacy_document


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def ingest_file(
    s,
    file_path: str,
    doc_code: str,
    title: str,
    major: str,
    grade: int,
    doc_type: str = "plan",
    legacy: bool | None = None,
) -> int:
    """解析并入库，返回 document_id。同 doc_code 重复入库时先清理旧数据。"""
    if legacy is None:
        legacy = is_legacy_document(doc_code, Path(file_path).name)

    blocks, page_count = parse_document(file_path, legacy)
    file_sha = sha256_file(file_path)
    total_chars = sum(len(b.text_plain) for b in blocks)

    # 幂等：删除旧记录
    old = s.query(Document).filter(Document.doc_code == doc_code).first()
    if old:
        s.query(Chunk).filter(Chunk.document_id == old.id).delete()
        s.query(Block).filter(Block.document_id == old.id).delete()
        s.delete(old)
        s.flush()

    doc = Document(
        doc_code=doc_code, title=title, major=major, grade=grade,
        doc_type=doc_type, file_path=file_path, file_sha256=file_sha,
        page_count=page_count, char_count=total_chars, parse_status="parsed",
    )
    s.add(doc)
    s.flush()

    # 构建路径（section 层级）
    path_stack: list[tuple[int, str]] = []
    block_rows = []
    for bi, b in enumerate(blocks):
        if b.block_type == "section":
            while path_stack and path_stack[-1][0] >= b.depth:
                path_stack.pop()
            path_stack.append((b.depth, b.heading))
        path = " > ".join(p[1] for p in path_stack)
        blk = Block(
            document_id=doc.id, block_type=b.block_type, heading=b.heading,
            path=path, depth=b.depth, page_start=b.page_start, page_end=b.page_end,
            order_index=bi, text_plain=b.text_plain,
            structured_json=json.dumps({"table_no": b.table.table_no, "headers": b.table.headers,
                                        "credit_col": b.table.credit_col}, ensure_ascii=False) if b.table else None,
        )
        s.add(blk)
        s.flush()
        block_rows.append(blk)

    # 切块
    chunks = chunk_blocks(doc.id, doc_code, grade, blocks)
    for ci, c in enumerate(chunks):
        block = _find_block(block_rows, c)
        ch = Chunk(
            block_id=block.id if block else (block_rows[0].id if block_rows else None),
            document_id=doc.id, chunk_type=c["chunk_type"],
            seq_in_block=ci, text=c["text"],
            structured_json=c["structured_json"], grade=c["grade"], doc_code=c["doc_code"],
            page_no=c["page_no"], row_no=c["row_no"], table_no=c["table_no"],
            course_code=c["course_code"], module_code=c.get("module_code"),
            is_subtotal=c["is_subtotal"],
            has_inherited=c["has_inherited"],
            chunk_hash=hashlib.sha1(c["text"].encode()).hexdigest(),
        )
        s.add(ch)

    s.commit()
    return doc.id


def _find_block(block_rows: list[Block], chunk: dict) -> Block | None:
    table_no = chunk.get("table_no")
    if table_no:
        for b in block_rows:
            if b.block_type == "table" and b.structured_json and table_no in (b.structured_json or ""):
                return b
    return block_rows[0] if block_rows else None
