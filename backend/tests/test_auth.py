"""Tests for RSA transport encryption, scrypt/AES-GCM storage, JWT revocation, RBAC, and SQLite migration."""
from __future__ import annotations

import sqlite3

from sqlalchemy import inspect, text

from app.api.deps import get_registry
from app.core.config import get_settings, now_iso
from app.core.crypto import encrypt_with_public_key_pem
from app.db.models import AuditLog, Chunk, SystemSecret, User
from app.db.session import create_sqlite_engine, init_db
from app.modules.auth.service import MASTER_REGISTER_KEY_NAME
from tests.conftest import seed_minimal_plans


def _get_pub_key(client) -> tuple[str, str]:
    resp = client.get("/api/auth/public-key")
    assert resp.status_code == 200
    data = resp.json()
    assert data["algorithm"] == "RSA-OAEP-SHA256"
    assert "BEGIN PUBLIC KEY" in data["public_key_pem"]
    return data["key_id"], data["public_key_pem"]


def _enc(pem: str, text_val: str) -> str:
    return encrypt_with_public_key_pem(pem, text_val)


def _register(
    client,
    username: str,
    password: str,
    *,
    role: str = "user",
    admin_key: str | None = None,
    default_major: str | None = None,
    default_enrollment_ym: str | None = None,
    display_name: str | None = None,
    remember_me: bool = False,
):
    key_id, pem = _get_pub_key(client)
    payload = {
        "username": username,
        "encrypted_password": _enc(pem, password),
        "key_id": key_id,
        "role": role,
        "remember_me": remember_me,
    }
    if admin_key is not None:
        payload["encrypted_admin_key"] = _enc(pem, admin_key)
    if default_major is not None:
        payload["default_major"] = default_major
    if default_enrollment_ym is not None:
        payload["default_enrollment_ym"] = default_enrollment_ym
    if display_name is not None:
        payload["display_name"] = display_name
    return client.post("/api/auth/register", json=payload)


def _login(client, username: str, password: str, *, remember_me: bool = False):
    key_id, pem = _get_pub_key(client)
    return client.post(
        "/api/auth/login",
        json={
            "username": username,
            "encrypted_password": _enc(pem, password),
            "key_id": key_id,
            "remember_me": remember_me,
        },
    )


def test_bootstrap_super_admin_and_zero_plaintext_in_db(db_session):
    settings = get_settings()
    reg = get_registry()
    reg.auth.bootstrap_defaults(db_session)

    super_user = db_session.query(User).filter(User.role == "super_admin").first()
    assert super_user is not None
    assert super_user.username == settings.super_admin_username
    assert super_user.password_hash.startswith("scrypt$")
    assert settings.super_admin_password not in super_user.password_hash

    secret = (
        db_session.query(SystemSecret)
        .filter(SystemSecret.secret_key == MASTER_REGISTER_KEY_NAME)
        .first()
    )
    assert secret is not None
    assert settings.master_admin_register_key not in secret.encrypted_value
    assert settings.master_admin_register_key not in secret.value_sha256

    # Rotate key & change hash, ensure bootstrap does NOT overwrite
    old_hash = super_user.password_hash
    super_user.password_hash = old_hash + "_keep"
    secret.encrypted_value = "custom_encrypted_keep"
    secret.value_sha256 = "custom_sha_keep"
    db_session.commit()

    reg.auth.bootstrap_defaults(db_session)
    db_session.refresh(super_user)
    db_session.refresh(secret)
    assert super_user.password_hash == old_hash + "_keep"
    assert secret.encrypted_value == "custom_encrypted_keep"
    assert secret.value_sha256 == "custom_sha_keep"


def test_public_key_and_rsa_register_login_user(client):
    r_reg = _register(
        client,
        "student01",
        "Pass1234",
        role="user",
        display_name="张三",
        default_major="软件工程",
        default_enrollment_ym="2024-09",
    )
    assert r_reg.status_code == 200
    body = r_reg.json()
    assert body["user"]["username"] == "student01"
    assert body["user"]["role"] == "user"
    assert body["user"]["default_major"] == "软件工程"
    assert body["user"]["default_enrollment_ym"] == "2024-09"
    assert body["expires_in"] == 24 * 3600

    # Duplicate username -> 409
    assert _register(client, "student01", "Pass1234").status_code == 409

    # /api/auth/me works with Bearer token
    me = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["user"]["display_name"] == "张三"
    assert isinstance(me.json()["available_majors"], list)

    # remember_me=True -> 7 days TTL
    r_login_7d = _login(client, "student01", "Pass1234", remember_me=True)
    assert r_login_7d.status_code == 200
    assert r_login_7d.json()["expires_in"] == 7 * 86400

    # key_id mismatch -> 400 AUTH_KEY_EXPIRED
    _, pem = _get_pub_key(client)
    r_bad_kid = client.post(
        "/api/auth/login",
        json={
            "username": "student01",
            "encrypted_password": _enc(pem, "Pass1234"),
            "key_id": "deadbeef0000",
        },
    )
    assert r_bad_kid.status_code == 400
    assert r_bad_kid.json()["error"]["code"] == "AUTH_KEY_EXPIRED"


def test_admin_register_key_validation_and_forbid_super_admin_register(client):
    settings = get_settings()

    # Missing admin key -> 403
    r_missing = _register(client, "admin_miss", "AdminPass1", role="admin")
    assert r_missing.status_code == 403
    assert r_missing.json()["error"]["code"] == "INVALID_ADMIN_REGISTER_KEY"

    # Wrong admin key -> 403
    r_wrong = _register(
        client, "admin_bad", "AdminPass1", role="admin", admin_key="WRONG-KEY-123"
    )
    assert r_wrong.status_code == 403
    assert r_wrong.json()["error"]["code"] == "INVALID_ADMIN_REGISTER_KEY"

    # Forbid registering super_admin directly -> 403
    r_super = _register(
        client,
        "evil_super",
        "AdminPass1",
        role="super_admin",
        admin_key=settings.master_admin_register_key,
    )
    assert r_super.status_code == 403
    assert r_super.json()["error"]["code"] == "FORBIDDEN"

    # Valid master register key -> 200 with role='admin'
    r_ok = _register(
        client,
        "admin_ok",
        "AdminPass1",
        role="admin",
        admin_key=settings.master_admin_register_key,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["user"]["role"] == "admin"


def test_password_strength_and_login_lockout(client):
    for weak in ("1234567", "abcdefgh", "12345678"):
        resp = _register(client, "weak_user", weak)
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "WEAK_PASSWORD"

    assert _register(client, "lock_user", "Valid1234").status_code == 200

    for attempt in range(4):
        r_fail = _login(client, "lock_user", "WrongPass1")
        assert r_fail.status_code == 401
        assert r_fail.json()["error"]["code"] == "INVALID_CREDENTIALS"
        assert r_fail.json()["error"]["detail"]["remaining_attempts"] == 4 - attempt

    # 5th failure triggers lockout (429)
    r_fifth = _login(client, "lock_user", "WrongPass1")
    assert r_fifth.status_code == 429
    assert r_fifth.json()["error"]["code"] == "ACCOUNT_LOCKED"

    # Even the correct password is blocked while locked
    r_locked = _login(client, "lock_user", "Valid1234")
    assert r_locked.status_code == 429
    assert r_locked.json()["error"]["code"] == "ACCOUNT_LOCKED"


def test_change_password_and_logout_revoke_old_jwt(client):
    r_reg = _register(client, "pwd_user", "OldPass123")
    assert r_reg.status_code == 200
    old_token = r_reg.json()["access_token"]

    key_id, pem = _get_pub_key(client)
    # Wrong old password -> 401
    r_bad_old = client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {old_token}"},
        json={
            "encrypted_old_password": _enc(pem, "WrongOld1"),
            "encrypted_new_password": _enc(pem, "NewPass456"),
            "key_id": key_id,
        },
    )
    assert r_bad_old.status_code == 401

    # Valid password change -> new token works, old token revoked
    r_chg = client.post(
        "/api/auth/change-password",
        headers={"Authorization": f"Bearer {old_token}"},
        json={
            "encrypted_old_password": _enc(pem, "OldPass123"),
            "encrypted_new_password": _enc(pem, "NewPass456"),
            "key_id": key_id,
        },
    )
    assert r_chg.status_code == 200
    new_token = r_chg.json()["access_token"]

    r_old_me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_token}"})
    assert r_old_me.status_code == 401
    assert r_old_me.json()["error"]["code"] == "TOKEN_REVOKED"

    assert (
        client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code
        == 200
    )

    # Logout revokes new_token immediately
    r_out = client.post(
        "/api/auth/logout", headers={"Authorization": f"Bearer {new_token}"}
    )
    assert r_out.status_code == 200
    r_after = client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_token}"})
    assert r_after.status_code == 401
    assert r_after.json()["error"]["code"] == "TOKEN_REVOKED"


def test_profile_update(client):
    token = _register(client, "prof_user", "ProfPass12").json()["access_token"]
    r_upd = client.put(
        "/api/auth/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "display_name": "李四",
            "default_major": "网络空间安全",
            "default_enrollment_ym": "2023-09",
        },
    )
    assert r_upd.status_code == 200
    data = r_upd.json()
    assert data["display_name"] == "李四"
    assert data["default_major"] == "网络空间安全"
    assert data["default_enrollment_ym"] == "2023-09"

    # Invalid enrollment_ym -> 422
    r_bad_ym = client.put(
        "/api/auth/profile",
        headers={"Authorization": f"Bearer {token}"},
        json={"default_enrollment_ym": "2023-13"},
    )
    assert r_bad_ym.status_code == 422


def test_super_admin_key_rotation_and_user_management(client, db_session):
    settings = get_settings()

    user_res = _register(client, "normal_u", "UserPass12", role="user").json()
    user_token = user_res["access_token"]
    user_id = user_res["user"]["id"]

    admin_res = _register(
        client,
        "sub_admin",
        "AdminPass12",
        role="admin",
        admin_key=settings.master_admin_register_key,
    ).json()
    admin_token = admin_res["access_token"]

    # user and admin are forbidden from /api/admin/auth/*
    for tok in (user_token, admin_token):
        hdr = {"Authorization": f"Bearer {tok}"}
        assert client.get("/api/admin/auth/register-key", headers=hdr).status_code == 403
        assert client.get("/api/admin/auth/users", headers=hdr).status_code == 403

    # super_admin logs in
    super_res = _login(
        client, settings.super_admin_username, settings.super_admin_password
    ).json()
    super_hdr = {"Authorization": f"Bearer {super_res['access_token']}"}
    super_id = super_res["user"]["id"]

    # View initial register key
    r_key = client.get("/api/admin/auth/register-key", headers=super_hdr)
    assert r_key.status_code == 200
    initial_key = r_key.json()["register_key"]
    assert initial_key == settings.master_admin_register_key

    # Random rotation invalidates old key & enables new key
    r_rot = client.put("/api/admin/auth/register-key", headers=super_hdr, json={})
    assert r_rot.status_code == 200
    new_key = r_rot.json()["register_key"]
    assert new_key != initial_key
    assert new_key.startswith("CRAG-")

    assert (
        _register(client, "adm_old", "AdminPass12", role="admin", admin_key=initial_key).status_code
        == 403
    )
    assert (
        _register(client, "adm_new", "AdminPass12", role="admin", admin_key=new_key).status_code
        == 200
    )

    # Custom encrypted key rotation
    kid, pem = _get_pub_key(client)
    r_custom = client.put(
        "/api/admin/auth/register-key",
        headers=super_hdr,
        json={"encrypted_new_key": _enc(pem, "MyCustomKey-2026"), "key_id": kid},
    )
    assert r_custom.status_code == 200
    assert r_custom.json()["register_key"] == "MyCustomKey-2026"
    assert (
        _register(
            client, "adm_custom", "AdminPass12", role="admin", admin_key="MyCustomKey-2026"
        ).status_code
        == 200
    )

    # Verify audit log has zero plaintext secrets
    all_payloads = " ".join(
        r.payload_json or "" for r in db_session.query(AuditLog).all()
    )
    assert "MyCustomKey-2026" not in all_payloads
    assert "UserPass12" not in all_payloads
    assert "AdminPass12" not in all_payloads

    # List users with filter
    r_list = client.get("/api/admin/auth/users?role=user", headers=super_hdr)
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 1
    assert r_list.json()["items"][0]["username"] == "normal_u"

    # Disable user -> existing JWT immediately returns 401 ACCOUNT_DISABLED, login returns 403
    r_dis = client.patch(
        f"/api/admin/auth/users/{user_id}/status",
        headers=super_hdr,
        json={"is_active": False},
    )
    assert r_dis.status_code == 200
    assert r_dis.json()["is_active"] is False

    r_me_dis = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {user_token}"}
    )
    assert r_me_dis.status_code == 401
    assert r_me_dis.json()["error"]["code"] == "ACCOUNT_DISABLED"
    assert _login(client, "normal_u", "UserPass12").status_code == 403

    # Re-enable user -> login works again
    assert (
        client.patch(
            f"/api/admin/auth/users/{user_id}/status",
            headers=super_hdr,
            json={"is_active": True},
        ).status_code
        == 200
    )
    assert _login(client, "normal_u", "UserPass12").status_code == 200

    # Cannot disable or delete self
    assert (
        client.patch(
            f"/api/admin/auth/users/{super_id}/status",
            headers=super_hdr,
            json={"is_active": False},
        ).status_code
        == 403
    )
    assert (
        client.delete(f"/api/admin/auth/users/{super_id}", headers=super_hdr).status_code
        == 403
    )

    # Delete regular user
    assert (
        client.delete(f"/api/admin/auth/users/{user_id}", headers=super_hdr).status_code
        == 200
    )
    assert _login(client, "normal_u", "UserPass12").status_code == 401


def test_sqlite_inplace_migration_preserves_existing_data(tmp_path):
    legacy_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(legacy_db)
    conn.executescript(
        """
        CREATE TABLE documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            major TEXT NOT NULL DEFAULT '软件工程',
            grade INTEGER NOT NULL,
            doc_type TEXT NOT NULL,
            version_tag TEXT NOT NULL DEFAULT 'v1',
            revision_status TEXT NOT NULL DEFAULT 'final',
            file_path TEXT NOT NULL,
            file_sha256 TEXT NOT NULL,
            parse_status TEXT NOT NULL DEFAULT 'online',
            parse_version INTEGER NOT NULL DEFAULT 1,
            is_answerable INTEGER NOT NULL DEFAULT 1,
            uploaded_at TEXT NOT NULL
        );
        CREATE TABLE sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_key TEXT NOT NULL UNIQUE,
            major TEXT NOT NULL DEFAULT '软件工程',
            enrollment_ym TEXT,
            grade INTEGER,
            client_label TEXT,
            turn_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            last_active_at TEXT NOT NULL
        );
        CREATE TABLE student_transcript (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_hash TEXT NOT NULL,
            major TEXT NOT NULL DEFAULT '软件工程',
            course_name_raw TEXT NOT NULL,
            credit REAL NOT NULL,
            is_passed INTEGER NOT NULL DEFAULT 1,
            match_status TEXT NOT NULL DEFAULT 'matched',
            source TEXT NOT NULL DEFAULT 'paste',
            imported_at TEXT NOT NULL
        );
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (
                event_type IN ('refusal','citation','assertion_check','gate1_block',
                               'parse_fail','api_error','degrade','manual_fix')
            ),
            session_id INTEGER,
            message_id INTEGER,
            payload_json TEXT,
            duration_ms INTEGER
        );
        INSERT INTO documents (doc_code, title, grade, doc_type, file_path, file_sha256, uploaded_at)
            VALUES ('SE-2024-PLAN-v1', '软件工程2024', 2024, 'plan', 'docs/a.pdf', 'sha', '2026-01-01T00:00:00+08:00');
        INSERT INTO sessions (session_key, major, created_at, last_active_at)
            VALUES ('sess-legacy-1', '软件工程', '2026-01-01T00:00:00+08:00', '2026-01-01T00:00:00+08:00');
        INSERT INTO student_transcript (student_hash, course_name_raw, credit, imported_at)
            VALUES ('stu_legacy', '数据结构', 4.0, '2026-01-01T00:00:00+08:00');
        INSERT INTO audit_log (ts, event_type, payload_json)
            VALUES ('2026-01-01T00:00:00+08:00', 'refusal', '{"legacy": true}');
        """
    )
    conn.commit()
    conn.close()

    engine = create_sqlite_engine(legacy_db)
    init_db(engine)
    # Run twice to verify full idempotency
    init_db(engine)

    insp = inspect(engine)
    tables = set(insp.get_table_names())
    assert {"users", "system_secrets"}.issubset(tables)
    assert "user_id" in {c["name"] for c in insp.get_columns("sessions")}
    assert "user_id" in {c["name"] for c in insp.get_columns("student_transcript")}

    with engine.begin() as c:
        assert c.execute(text("SELECT COUNT(*) FROM documents")).scalar() == 1
        assert c.execute(text("SELECT COUNT(*) FROM sessions")).scalar() == 1
        assert c.execute(text("SELECT COUNT(*) FROM student_transcript")).scalar() == 1
        assert c.execute(text("SELECT COUNT(*) FROM audit_log")).scalar() == 1
        c.execute(
            text(
                "INSERT INTO audit_log (ts, event_type, payload_json) "
                "VALUES (:ts, 'auth_register', '{}')"
            ),
            {"ts": now_iso()},
        )
        assert c.execute(text("SELECT COUNT(*) FROM audit_log")).scalar() == 2

    engine.dispose()


def test_chat_session_isolation_between_users(client, db_session):
    seed_minimal_plans(db_session)
    ua = _register(client, "iso_user_a", "PassA1234").json()
    ub = _register(client, "iso_user_b", "PassB1234").json()
    ha = {"Authorization": f"Bearer {ua['access_token']}"}
    hb = {"Authorization": f"Bearer {ub['access_token']}"}

    r_create = client.post(
        "/api/chat/sessions",
        headers=ha,
        json={"major": "软件工程", "enrollment_ym": "2024-09"},
    )
    assert r_create.status_code == 200
    sess_key = r_create.json()["session_key"]

    list_a = client.get("/api/chat/sessions", headers=ha)
    list_b = client.get("/api/chat/sessions", headers=hb)
    assert list_a.status_code == 200 and len(list_a.json()) == 1
    assert list_a.json()[0]["session_key"] == sess_key
    assert list_b.status_code == 200 and len(list_b.json()) == 0

    # User B cannot view, query, or delete User A's session
    assert client.get(f"/api/chat/sessions/{sess_key}", headers=hb).status_code == 403
    assert (
        client.delete(f"/api/chat/sessions/{sess_key}", headers=hb).status_code == 403
    )
    assert (
        client.post(
            "/api/chat/query",
            headers=hb,
            json={"session_key": sess_key, "question": "数据结构几学分？"},
        ).status_code
        == 403
    )

    # User A can view and delete own session
    assert client.get(f"/api/chat/sessions/{sess_key}", headers=ha).status_code == 200
    assert (
        client.delete(f"/api/chat/sessions/{sess_key}", headers=ha).status_code == 200
    )
    assert client.get("/api/chat/sessions", headers=ha).json() == []


def test_credit_isolation_latest_and_clear(client, db_session):
    seed_minimal_plans(db_session)
    ua = _register(client, "cred_user_a", "PassA1234").json()
    ub = _register(client, "cred_user_b", "PassB1234").json()
    ha = {"Authorization": f"Bearer {ua['access_token']}"}
    hb = {"Authorization": f"Bearer {ub['access_token']}"}
    uid_a = ua["user"]["id"]
    uid_b = ub["user"]["id"]

    # User A imports one 4.0-credit course
    r_a = client.post(
        "/api/credit/analyze",
        headers=ha,
        json={
            "major": "软件工程",
            "grade": 2024,
            "rows": [
                {
                    "course_code": "800ZP023",
                    "course_name": "数据结构",
                    "credit": 4.0,
                    "score_raw": "90",
                    "score_num": 90.0,
                }
            ],
        },
    )
    assert r_a.status_code == 200
    data_a = r_a.json()
    assert data_a["student_hash"] == f"uid_{uid_a}"
    assert data_a["total_earned"] == 4.0

    # User B tries to forge User A's student_hash on analyze & gap -> isolated to User B
    r_b = client.post(
        "/api/credit/analyze",
        headers=hb,
        json={
            "student_hash": f"uid_{uid_a}",
            "major": "软件工程",
            "grade": 2024,
            "rows": [],
        },
    )
    assert r_b.status_code == 200
    assert r_b.json()["student_hash"] == f"uid_{uid_b}"
    assert r_b.json()["total_earned"] == 0.0

    r_gap_b = client.get(
        f"/api/credit/gap?student_hash=uid_{uid_a}&major=软件工程&grade=2024&module_code=专业基础课",
        headers=hb,
    )
    assert r_gap_b.status_code == 200
    assert r_gap_b.json()["earned_credit"] == 0.0

    # User A retrieves latest persisted transcript & summary
    r_latest = client.get("/api/credit/latest?major=软件工程&grade=2024", headers=ha)
    assert r_latest.status_code == 200
    latest_body = r_latest.json()
    assert latest_body["has_data"] is True
    assert len(latest_body["rows"]) == 1
    assert latest_body["summary"]["total_earned"] == 4.0

    # User B's latest is empty
    assert (
        client.get("/api/credit/latest?major=软件工程&grade=2024", headers=hb).json()[
            "has_data"
        ]
        is False
    )

    # User A clears transcript
    r_del = client.delete("/api/credit/transcript?major=软件工程", headers=ha)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] == 1
    assert (
        client.get("/api/credit/latest?major=软件工程&grade=2024", headers=ha).json()[
            "has_data"
        ]
        is False
    )


def test_business_routes_rbac_and_pdf_query_token(client, db_session, tmp_path):
    _, d24 = seed_minimal_plans(db_session)
    pdf_file = tmp_path / "SE-2024-PLAN-v1.pdf"
    pdf_file.write_bytes(b"%PDF-1.4\n%fake\n")
    d24.file_path = str(pdf_file)
    db_session.commit()

    ch = db_session.query(Chunk).filter(Chunk.document_id == d24.id).first()
    assert ch is not None

    # Open health endpoint
    assert client.get("/api/health").status_code == 200

    # Protected endpoints reject unauthenticated requests with 401
    assert client.get("/api/documents").status_code == 401
    assert client.get(f"/api/chunks/{ch.id}/context").status_code == 401
    assert client.get("/api/documents/SE-2024-PLAN-v1/file").status_code == 401
    assert client.post("/api/credit/parse-paste", json={"text": ""}).status_code == 401
    assert client.get("/api/credit/latest").status_code == 401
    assert client.get("/api/health/deps").status_code == 401

    ua = _register(client, "rbac_student", "Student123").json()
    tok = ua["access_token"]
    hu = {"Authorization": f"Bearer {tok}"}

    assert client.get("/api/documents", headers=hu).status_code == 200
    assert client.get(f"/api/chunks/{ch.id}/context", headers=hu).status_code == 200
    assert (
        client.post("/api/credit/parse-paste", headers=hu, json={"text": ""}).status_code
        == 200
    )
    assert client.get("/api/credit/latest", headers=hu).status_code == 200
    assert client.get("/api/health/deps", headers=hu).status_code == 403

    # Query token works for PDF inline preview, invalid token rejected
    assert client.get(f"/api/documents/SE-2024-PLAN-v1/file?token={tok}").status_code == 200
    assert client.get("/api/documents/SE-2024-PLAN-v1/file?token=bad").status_code == 401
