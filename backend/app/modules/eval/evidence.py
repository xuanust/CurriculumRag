"""Resolve frozen test-set evidence against a newly ingested SQLite corpus."""
from collections import defaultdict
from typing import Any

from sqlalchemy.orm import Session

from app.db.models import Chunk

_LOCATION = ("doc_code", "major", "grade", "page_no", "row_no", "chunk_type")


def resolve_evidence(db: Session, cases: list[dict[str, Any]]) -> list[str]:
    """Update in-memory IDs only when a span uniquely identifies a local chunk."""
    locations = defaultdict(list)
    columns = [getattr(Chunk, name) for name in _LOCATION]
    for cid, text, module, *location in db.query(Chunk.id, Chunk.text, Chunk.module_code, *columns):
        locations[tuple(location)].append((cid, text, module))

    errors = []
    for case in cases:
        remap: dict[int, int] = {}
        spans = case.get("gold_spans_json") or []
        for span in spans:
            old = span["chunk_id"]
            matches = locations.get(tuple(span.get(k) for k in _LOCATION), [])
            if len(matches) > 1:
                terms = span.get("key_terms") or []
                hits = [m for m in matches if all(str(k) in m[1] for k in terms)]
                if hits or case.get("question_type") != "credit":
                    matches = hits
            if len(matches) > 1 and case.get("question_type") == "credit":
                # build_testset._bl_chunk uses module headings. Credit numbers
                # originate in the transcript and need not appear in a heading.
                truth = case.get("expected_credit_truth") or {}
                module = truth.get("module_code")
                if truth.get("baseline_status") == "missing":
                    module = "专业基础课"
                elif not module:
                    module = "公共基础课" if case.get("grade") == 2020 else "专业基础课"
                matches = [m for m in matches if m[2] == module]
            if len(matches) != 1:
                errors.append(f"[Q1] {case['case_uid']}: evidence {old} has {len(matches)} matches")
                continue
            remap[old] = matches[0][0]
        ids = case.get("gold_chunk_ids") or []
        if len(remap) != len(spans):
            continue
        if set(ids) != set(remap):
            errors.append(f"[Q1] {case['case_uid']}: inconsistent gold IDs and spans")
            continue
        case["gold_chunk_ids"] = [remap[i] for i in ids]
        for span in spans:
            span["chunk_id"] = remap[span["chunk_id"]]
    return errors
