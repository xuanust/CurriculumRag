"""Shared pytest fixtures with isolated temporary SQLite database and mock providers."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_registry
from app.core.config import get_settings, now_iso
from app.core.crypto import encrypt_with_public_key_pem
from app.db.models import Block, Chunk, Course, Document
from app.db.session import get_session_factory, reset_engine
from app.main import create_app
from app.providers.base import ProviderError
from app.providers.llm import LLMResponse


class FakeLLMProvider:
    def __init__(self, reply: str = "数据结构为专业平台课，4.0学分[1]。", fail: bool = False) -> None:
        self.available = True
        self.reply = reply
        self.fail = fail

    async def chat(self, messages, **_kwargs) -> LLMResponse:
        if self.fail:
            raise ProviderError("deepseek", "simulated 500", status_code=500)
        # If clause extraction prompt
        content = messages[0]["content"]
        if "条件型断言" in content:
            return LLMResponse(content="[]", token_in=10, token_out=2)
        return LLMResponse(content=self.reply, token_in=50, token_out=20)

    async def stream_chat(self, messages, *, usage_out=None, **_kwargs) -> AsyncIterator[str]:
        if self.fail:
            raise ProviderError("deepseek", "simulated stream failure", status_code=500)
        if usage_out is not None:
            usage_out["token_in"] = 50
            usage_out["token_out"] = 20
        yield self.reply

    async def probe(self):
        return {"reachable": not self.fail, "latency_ms": 10, "model": "fake-llm"}


class FakeEmbedProvider:
    def __init__(self, dim: int = 8, fail: bool = False) -> None:
        self.available = True
        self.dim = dim
        self.fail = fail

    async def embed(self, texts: list[str], *, batch: int | None = None) -> list[np.ndarray]:
        if self.fail:
            raise ProviderError("embedding", "simulated embed failure", status_code=500)
        out = []
        for t in texts:
            v = np.zeros(self.dim, dtype=np.float32)
            v[0] = 1.0
            if "数据结构" in t:
                v[1] = 1.0
            if "小计" in t:
                v[2] = 1.0
            v /= np.linalg.norm(v)
            out.append(v)
        return out

    async def embed_query(self, text: str) -> np.ndarray:
        return (await self.embed([text]))[0]

    async def probe(self):
        return {"reachable": not self.fail, "latency_ms": 5, "model": "fake-embed"}


class FakeRerankProvider:
    def __init__(self, score: float = 0.85, fail: bool = False) -> None:
        self.available = True
        self.score = score
        self.fail = fail

    async def rerank(self, query: str, docs: list[str], *, top_n: int = 6):
        if self.fail:
            raise ProviderError("rerank", "simulated rerank failure", status_code=500)
        return [(i, max(0.0, self.score - i * 0.05)) for i in range(min(top_n, len(docs)))]

    async def probe(self):
        return {"reachable": not self.fail, "latency_ms": 5, "model": "fake-rerank"}


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("JWT_SECRET_KEY", "test-jwt-secret-key-for-pytest-32chars")
    monkeypatch.setenv("SUPER_ADMIN_USERNAME", "superadmin")
    monkeypatch.setenv("SUPER_ADMIN_PASSWORD", "Admin@2024")
    monkeypatch.setenv("MASTER_ADMIN_REGISTER_KEY", "TEST-MASTER-KEY-2024")
    monkeypatch.setenv("ENABLE_ADMIN_WRITE", "true")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-ds-key-123456")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-dashscope-key-123456")
    get_settings.cache_clear()
    reset_engine(db_file)
    reg = get_registry()
    reg.index_manager.invalidate()
    reg.reset()
    yield tmp_path
    reg.index_manager.invalidate()
    get_settings.cache_clear()


@pytest.fixture()
def db_session(isolated_env):
    db = get_session_factory()()
    try:
        yield db
    finally:
        db.close()


def seed_minimal_plans(db) -> tuple[Document, Document]:
    ts = now_iso()
    d20 = Document(
        doc_code="SE-2020-PLAN-v1",
        title="软件工程专业培养方案（2020版）",
        major="软件工程",
        grade=2020,
        effective_from_ym="2020-09",
        doc_type="plan",
        version_tag="v1",
        revision_status="final",
        file_path="docs/软件学院2020培养方案.pdf",
        file_sha256="sha20",
        parse_status="online",
        is_answerable=1,
        uploaded_at=ts,
    )
    d24 = Document(
        doc_code="SE-2024-PLAN-v1",
        title="软件工程专业培养方案（2024版）",
        major="软件工程",
        grade=2024,
        effective_from_ym="2024-09",
        doc_type="plan",
        version_tag="v1",
        revision_status="final",
        file_path="docs/软件学院2024培养方案.pdf",
        file_sha256="sha24",
        parse_status="online",
        is_answerable=1,
        uploaded_at=ts,
    )
    db.add_all([d20, d24])
    db.flush()

    b20 = Block(
        document_id=d20.id,
        block_type="table",
        heading="5.3.1 专业类平台课",
        path="5 课程设置 > 5.3.1 专业类平台课",
        depth=2,
        page_start=20,
        page_end=20,
        order_index=0,
        text_plain="数据结构 3.5 学分",
    )
    b24 = Block(
        document_id=d24.id,
        block_type="table",
        heading="5.3.1 专业基础课",
        path="5 课程设置 > 5.3.1 专业基础课",
        depth=2,
        page_start=9,
        page_end=9,
        order_index=0,
        text_plain="数据结构 4.0 学分",
    )
    db.add_all([b20, b24])
    db.flush()

    vec = np.array([1.0, 0, 0, 0, 0, 0, 0, 0], dtype=np.float32).tobytes()
    c20 = Chunk(
        block_id=b20.id,
        document_id=d20.id,
        chunk_type="table_row",
        seq_in_block=0,
        text="【5.3.1 专业类平台课｜第5行】\n课程编码：800ZP005；课程名称：数据结构；学分：3.5；总学时：48+15。",
        structured_json='{"课程编码":"800ZP005","课程名称":"数据结构","学分":"3.5","总学时":"48+15"}',
        major="软件工程",
        grade=2020,
        doc_code="SE-2020-PLAN-v1",
        page_no=20,
        row_no=5,
        course_code="800ZP005",
        module_code="专业平台课",
        token_len=30,
        embed_status="done",
        embedding=vec,
        embedding_dim=8,
        chunk_hash="h20",
        created_at=ts,
        updated_at=ts,
    )
    c24 = Chunk(
        block_id=b24.id,
        document_id=d24.id,
        chunk_type="table_row",
        seq_in_block=0,
        text="【5.3.1 专业基础课｜第10行】\n课程编码：800ZP023；课程名称：数据结构；学分：4.0；学时-理论：48；学时-实践实验：16。",
        structured_json='{"课程编码":"800ZP023","课程名称":"数据结构","学分":"4.0","学时-理论":"48","学时-实践实验":"16"}',
        major="软件工程",
        grade=2024,
        doc_code="SE-2024-PLAN-v1",
        page_no=9,
        row_no=10,
        course_code="800ZP023",
        module_code="专业基础课",
        token_len=35,
        embed_status="done",
        embedding=vec,
        embedding_dim=8,
        chunk_hash="h24",
        created_at=ts,
        updated_at=ts,
    )
    db.add_all([c20, c24])
    db.add_all(
        [
            Course(
                course_code="800ZP005",
                course_name_std="数据结构",
                credit=3.5,
                module_code="专业平台课",
                major="软件工程",
                grade=2020,
                document_id=d20.id,
            ),
            Course(
                course_code="800ZP023",
                course_name_std="数据结构",
                credit=4.0,
                module_code="专业基础课",
                major="软件工程",
                grade=2024,
                document_id=d24.id,
            ),
        ]
    )
    db.commit()
    return d20, d24


@pytest.fixture()
def client(isolated_env) -> TestClient:
    app = create_app()
    return TestClient(app)


def login_as(client: TestClient, username: str, password: str) -> dict:
    """Fetch RSA public key, encrypt password, log in, and return AuthResponse JSON."""
    pk = client.get("/api/auth/public-key").json()
    resp = client.post(
        "/api/auth/login",
        json={
            "username": username,
            "encrypted_password": encrypt_with_public_key_pem(
                pk["public_key_pem"], password
            ),
            "key_id": pk["key_id"],
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def register_user(
    client: TestClient,
    username: str,
    password: str,
    *,
    role: str = "user",
    admin_key: str | None = None,
) -> dict:
    """Fetch RSA public key, encrypt secrets, register user, and return AuthResponse JSON."""
    pk = client.get("/api/auth/public-key").json()
    payload = {
        "username": username,
        "encrypted_password": encrypt_with_public_key_pem(
            pk["public_key_pem"], password
        ),
        "key_id": pk["key_id"],
        "role": role,
    }
    if admin_key is not None:
        payload["encrypted_admin_key"] = encrypt_with_public_key_pem(
            pk["public_key_pem"], admin_key
        )
    resp = client.post("/api/auth/register", json=payload)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture()
def super_admin_headers(client: TestClient) -> dict[str, str]:
    settings = get_settings()
    auth = login_as(client, settings.super_admin_username, settings.super_admin_password)
    return {"Authorization": f"Bearer {auth['access_token']}"}


@pytest.fixture()
def user_headers(client: TestClient) -> dict[str, str]:
    auth = register_user(client, "pytest_student", "Student123", role="user")
    return {"Authorization": f"Bearer {auth['access_token']}"}
