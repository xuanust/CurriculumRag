"""Q1-Q5 automated quality gate validator and DB importer for eval/testset/testset_v1.jsonl."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import now_iso
from app.db.models import Chunk, Course, Document, EvalCase
from app.db.session import get_session_factory
from app.modules.eval.evidence import resolve_evidence

DEFAULT_TESTSET = REPO_ROOT / "eval" / "testset" / "testset_v1.jsonl"


def validate_testset(testset_path: Path = DEFAULT_TESTSET, db=None) -> list[str]:
    """Validate testset_v1.jsonl against Q1-Q5 rules and return list of error strings (empty = pass)."""
    errors: list[str] = []
    if not testset_path.is_file():
        return [f"Testset file not found: {testset_path}"]

    cases = [
        json.loads(line)
        for line in testset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    # Quota check
    if len(cases) != 120:
        errors.append(f"Expected 120 cases, got {len(cases)}")
    by_type = Counter(c.get("question_type") for c in cases)
    expected_counts = {"direct": 60, "multihop": 25, "credit": 15, "out_of_scope": 20}
    for k, exp in expected_counts.items():
        if by_type.get(k, 0) != exp:
            errors.append(f"Type quota mismatch for {k}: expected {exp}, got {by_type.get(k, 0)}")

    smoke_by_type = Counter(c.get("question_type") for c in cases if c.get("in_smoke_40"))
    expected_smoke = {"direct": 15, "multihop": 10, "credit": 5, "out_of_scope": 10}
    for k, exp in expected_smoke.items():
        if smoke_by_type.get(k, 0) != exp:
            errors.append(
                f"Smoke-40 quota mismatch for {k}: expected {exp}, got {smoke_by_type.get(k, 0)}"
            )

    uids = [c.get("case_uid") for c in cases]
    if len(set(uids)) != len(uids):
        errors.append("Duplicate case_uid detected")

    own_db = False
    if db is None:
        db = get_session_factory()()
        own_db = True

    try:
        errors.extend(resolve_evidence(db, cases))
        chunk_reuse: Counter[int] = Counter()
        for c in cases:
            uid = c.get("case_uid", "?")
            qtype = c.get("question_type")
            gold_ids = c.get("gold_chunk_ids") or []

            # Q5: major & grade (or compare_grades) present
            if not c.get("major"):
                errors.append(f"[Q5] {uid}: missing major")
            if c.get("grade") is None and not c.get("compare_grades"):
                errors.append(f"[Q5] {uid}: missing grade / compare_grades")

            if qtype in ("direct", "multihop", "credit"):
                # Q1: standard_answer & >=1 valid gold_chunk_id + gold_spans_json
                if not (c.get("standard_answer") or "").strip():
                    errors.append(f"[Q1] {uid}: empty standard_answer")
                if not gold_ids:
                    errors.append(f"[Q1] {uid}: empty gold_chunk_ids")
                spans = c.get("gold_spans_json") or []
                if not spans:
                    errors.append(f"[Q1] {uid}: empty gold_spans_json")

                gold_texts: list[str] = []
                for gid in gold_ids:
                    chunk_reuse[int(gid)] += 1
                    ch = db.query(Chunk).filter(Chunk.id == int(gid)).first()
                    if ch is None:
                        errors.append(f"[Q1] {uid}: gold_chunk_id {gid} not found in DB")
                    else:
                        gold_texts.append(ch.text or "")

                # Q2: 1..4 key_elements grounded in chunk text or expected_credit_truth
                ke = c.get("key_elements") or []
                if not (1 <= len(ke) <= 4):
                    errors.append(f"[Q2] {uid}: key_elements count must be 1..4, got {len(ke)}")
                else:
                    combined = "\n".join(gold_texts)
                    truth_str = json.dumps(c.get("expected_credit_truth") or {}, ensure_ascii=False)
                    for elem in ke:
                        s_elem = str(elem).strip()
                        if not s_elem:
                            errors.append(f"[Q2] {uid}: blank key_element")
                        elif s_elem not in combined and s_elem not in truth_str:
                            errors.append(
                                f"[Q2] {uid}: key_element '{s_elem}' not found in gold chunks or credit truth"
                            )

            elif qtype == "out_of_scope":
                # Q4: forbidden_entity / missing_version / missing_major truly absent in DB
                ent = c.get("forbidden_entity")
                if ent:
                    if db.query(Chunk).filter(Chunk.text.contains(ent)).count() > 0:
                        errors.append(f"[Q4] {uid}: forbidden entity '{ent}' found in chunks")
                    if db.query(Course).filter(Course.course_name_std.contains(ent)).count() > 0:
                        errors.append(f"[Q4] {uid}: forbidden entity '{ent}' found in courses")
                if c.get("subtype") in ("missing_version", "missing_major"):
                    cnt = (
                        db.query(Document)
                        .filter(Document.major == c["major"], Document.grade == c["grade"])
                        .count()
                    )
                    if cnt > 0:
                        errors.append(f"[Q4] {uid}: document unexpectedly exists for {(c['major'], c['grade'])}")

        # Q3: no single gold_chunk_id supports > 8 cases
        for gid, cnt in chunk_reuse.items():
            if cnt > 8:
                errors.append(f"[Q3] gold_chunk_id {gid} reused {cnt} times (> 8)")
    finally:
        if own_db:
            db.close()

    return errors


def import_to_db(testset_path: Path = DEFAULT_TESTSET) -> int:
    cases = [
        json.loads(line)
        for line in testset_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    db = get_session_factory()()
    ts = now_iso()
    try:
        errors = resolve_evidence(db, cases)
        if errors:
            raise ValueError("\n".join(errors))
        for c in cases:
            uid = c["case_uid"]
            row = db.query(EvalCase).filter(EvalCase.case_uid == uid).first()
            gold_ids_str = json.dumps(c.get("gold_chunk_ids") or [], ensure_ascii=False)
            gold_spans_str = json.dumps(c.get("gold_spans_json") or [], ensure_ascii=False)
            ke_str = json.dumps(c.get("key_elements") or [], ensure_ascii=False)
            note_payload = c.get("note") or ""
            if c.get("subtype"):
                note_payload = f"[{c['subtype']}] {note_payload}".strip()
            if row is None:
                row = EvalCase(
                    case_uid=uid,
                    question=c["question"],
                    question_type=c["question_type"],
                    major=c["major"],
                    grade=c.get("grade"),
                    standard_answer=c.get("standard_answer"),
                    gold_chunk_ids=gold_ids_str,
                    gold_spans_json=gold_spans_str,
                    key_elements=ke_str,
                    label_status=c.get("label_status", "human_verified"),
                    labeled_by="build_testset.py",
                    verified_by="validate_testset.py",
                    note=note_payload,
                    created_at=ts,
                )
                db.add(row)
            else:
                row.question = c["question"]
                row.question_type = c["question_type"]
                row.major = c["major"]
                row.grade = c.get("grade")
                row.standard_answer = c.get("standard_answer")
                row.gold_chunk_ids = gold_ids_str
                row.gold_spans_json = gold_spans_str
                row.key_elements = ke_str
                row.label_status = c.get("label_status", "human_verified")
                row.verified_by = "validate_testset.py"
                row.note = note_payload
        db.commit()
        return db.query(EvalCase).count()
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Q1-Q5 rules on testset_v1.jsonl")
    parser.add_argument("--path", type=Path, default=DEFAULT_TESTSET)
    parser.add_argument("--import-db", action="store_true", help="Upsert validated cases into eval_cases")
    args = parser.parse_args()

    errs = validate_testset(args.path)
    if errs:
        print(f"VALIDATION FAILED ({len(errs)} errors):")
        for e in errs:
            print("  -", e)
        sys.exit(1)

    print("VALIDATION PASSED: Q1-Q5 all green (120 cases, smoke_40=40).")
    if args.import_db:
        total = import_to_db(args.path)
        print(f"IMPORTED TO DB: eval_cases total={total}")


if __name__ == "__main__":
    main()
