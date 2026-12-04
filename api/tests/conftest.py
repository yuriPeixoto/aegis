from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic_settings import BaseSettings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.models  # noqa: F401 — registers all models on Base.metadata
from app.core.database import Base, get_db
from app.core.search_schema import EXTENSIONS_DDL, SEARCH_OBJECTS_DDL
from app.main import app
from app.services.user_service import UserService


class _TestSettings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/aegis_test"
    # Comma-separated hosts the tests must never connect to (e.g. the production
    # database server). Set AEGIS_TEST_BLOCKED_DB_HOSTS in api/.env.test.
    test_blocked_db_hosts: str = ""

    model_config = {
        "env_prefix": "AEGIS_",
        "env_file": str(Path(__file__).parent.parent / ".env.test"),
        "env_file_encoding": "utf-8",
    }


_TEST_SETTINGS = _TestSettings()
_TEST_DB_URL = _TEST_SETTINGS.database_url

# Safety guard: never run against production
_BLOCKED_HOSTS = {
    host.strip() for host in _TEST_SETTINGS.test_blocked_db_hosts.split(",") if host.strip()
}
for _host in _BLOCKED_HOSTS:
    if _host in _TEST_DB_URL:
        raise RuntimeError(
            "Tests apontam para produção! "
            "Crie api/.env.test com AEGIS_DATABASE_URL apontando para um banco local."
        )

_test_engine = create_async_engine(_TEST_DB_URL, poolclass=NullPool)
_TestSession = async_sessionmaker(
    bind=_test_engine, expire_on_commit=False, autocommit=False, autoflush=False
)


# ─── Schema lifecycle (session-scoped) ───────────────────────────────────────


@pytest.fixture(scope="session", autouse=True)
async def _create_schema() -> None:
    async with _test_engine.begin() as conn:
        # Search extensions, text search configuration and f_unaccent (migration 049)
        # must exist before the generated columns and indexes that use them.
        for statement in (*EXTENSIONS_DDL, *SEARCH_OBJECTS_DDL):
            await conn.execute(text(statement))
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with _test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await _test_engine.dispose()


@pytest.fixture(autouse=True)
async def _truncate_tables() -> None:
    """Limpa todas as linhas após cada teste para garantir isolamento."""
    yield
    async with _test_engine.begin() as conn:
        tables = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


# ─── Dependency override ──────────────────────────────────────────────────────


async def _override_get_db() -> AsyncSession:  # type: ignore[override]
    async with _TestSession() as session:
        yield session


app.dependency_overrides[get_db] = _override_get_db


# ─── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
async def db_session() -> AsyncSession:
    async with _TestSession() as session:
        yield session


@pytest.fixture
async def client() -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac


@pytest.fixture
async def admin_user(db_session: AsyncSession) -> dict:
    email = f"admin-{uuid.uuid4().hex[:8]}@aegis.test"
    password = "AdminP@ss1"
    user = await UserService(db_session).create(
        email=email,
        password=password,
        name="Test Admin",
        role="admin",
        must_change_password=False,
    )
    return {"id": user.id, "email": email, "password": password}


@pytest.fixture
async def admin_token_headers(client: AsyncClient, admin_user: dict) -> dict:
    resp = await client.post(
        "/v1/auth/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def admin_client(admin_token_headers: dict) -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=admin_token_headers,
    ) as ac:
        yield ac


@pytest.fixture
async def agent_user(db_session: AsyncSession) -> dict:
    email = f"agent-{uuid.uuid4().hex[:8]}@aegis.test"
    password = "AgentP@ss1"
    user = await UserService(db_session).create(
        email=email,
        password=password,
        name="Test Agent",
        role="agent",
        must_change_password=False,
    )
    return {"id": user.id, "email": email, "password": password}


@pytest.fixture
async def agent_token_headers(client: AsyncClient, agent_user: dict) -> dict:
    resp = await client.post(
        "/v1/auth/login",
        json={"email": agent_user["email"], "password": agent_user["password"]},
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest.fixture
async def agent_client(agent_token_headers: dict) -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers=agent_token_headers,
    ) as ac:
        yield ac


@pytest.fixture
def session_factory() -> async_sessionmaker[AsyncSession]:
    """Session factory on the test database, for code that opens its own sessions
    (the aegis-worker)."""
    return _TestSession


@pytest.fixture
async def source_with_webhook(admin_client: AsyncClient) -> dict:
    resp = await admin_client.post(
        "/v1/sources", json={"name": "Webhook Test Source", "slug": f"wh-{uuid.uuid4().hex[:8]}"}
    )
    assert resp.status_code == 201
    source = resp.json()

    # SourceCreate accepts webhook_url, but SourceService.create() ignores it —
    # only SourceService.update() (this PATCH) persists it.
    patch_resp = await admin_client.patch(
        f"/v1/sources/{source['id']}",
        json={"webhook_url": "http://gf.test/api/aegis/webhook"},
    )
    assert patch_resp.status_code == 200

    return source


@pytest.fixture
async def ingested_ticket(client: AsyncClient, source_with_webhook: dict) -> dict:
    external_id = f"SUP-2026-{uuid.uuid4().hex[:6].upper()}"
    resp = await client.post(
        "/v1/ingest/tickets",
        headers={"X-Aegis-Key": source_with_webhook["api_key"]},
        json={
            "external_id": external_id,
            "type": "bug",
            "priority": "high",
            "status": "open",
            "subject": "Webhook fixture ticket",
            "description": "n/a",
        },
    )
    assert resp.status_code == 200
    return {
        "ticket_id": resp.json()["ticket_id"],
        "external_id": external_id,
        "source_id": source_with_webhook["id"],
    }
