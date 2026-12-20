"""Departments: row-level security in Postgres and Supabase sign-in."""

from time import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError

from app import auth, search
from app.api import app
from app.auth import Caller, caller_from_claims
from app.config import get_settings
from app.db import SessionLocal
from app.ingest import index_document

SECRET = "a-test-secret-that-is-32-bytes-or-longer"
PAY = b"# Pay\n\nSalary bands for engineers are reviewed every March."
HANDBOOK = b"# Handbook\n\nEngineers get a laptop, and the salary is paid monthly."


def token(**app_metadata) -> str:
    claims = {"sub": "user-1", "aud": "authenticated", "exp": time() + 60}
    return jwt.encode({**claims, "app_metadata": app_metadata}, SECRET, algorithm="HS256")


async def visible(caller: Caller, query: str) -> set[str]:
    async with SessionLocal(caller) as db:
        return {hit.filename for hit in await search.hybrid_search(db, query, top_k=10)}


async def test_each_department_sees_only_its_own_and_shared_documents(db):
    await index_document(db, "pay.md", "md", PAY, "hr")
    await index_document(db, "handbook.md", "md", HANDBOOK)
    query = "salary bands for engineers"
    assert await visible(Caller(admin=True), query) == {"pay.md", "handbook.md"}
    assert await visible(Caller(department="hr"), query) == {"pay.md", "handbook.md"}
    assert await visible(Caller(department="sales"), query) == {"handbook.md"}
    assert await visible(Caller(), query) == {"handbook.md"}


async def test_the_database_refuses_writes_to_another_department(db):
    async with SessionLocal(Caller(department="sales")) as session:
        with pytest.raises(DBAPIError, match="row-level security"):
            await index_document(session, "pay.md", "md", PAY, "hr")


def test_department_and_admin_come_from_app_metadata():
    claims = {"sub": "u", "app_metadata": {"department": "hr", "role": "admin"}}
    assert caller_from_claims(claims) == Caller(department="hr", admin=True, user_id="u")
    assert caller_from_claims({"sub": "u", "user_metadata": {"role": "admin"}}) == Caller(
        user_id="u"
    )  # user_metadata is editable by the user, so it is ignored


@pytest.fixture
def supabase_auth(monkeypatch):
    monkeypatch.setenv("AUTH", "supabase")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_api_needs_a_token_and_keeps_departments_apart(db, supabase_auth):
    hr = {"Authorization": f"Bearer {token(department='hr')}"}
    sales = {"Authorization": f"Bearer {token(department='sales')}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/documents")).status_code == 401
        bad = {"Authorization": "Bearer not-a-token"}
        assert (await client.get("/documents", headers=bad)).status_code == 401

        upload = await client.post("/documents", headers=hr, files={"file": ("pay.md", PAY)})
        assert upload.status_code == 201
        assert upload.json()["department"] == "hr"
        other = await client.post(
            "/documents?department=hr", headers=sales, files={"file": ("x.md", PAY)}
        )
        assert other.status_code == 403

        assert [d["filename"] for d in (await client.get("/documents", headers=hr)).json()] == [
            "pay.md"
        ]
        assert (await client.get("/documents", headers=sales)).json() == []
        document = upload.json()["id"]
        assert (await client.delete(f"/documents/{document}", headers=sales)).status_code == 404
        assert (await client.delete(f"/documents/{document}", headers=hr)).status_code == 204


def test_tokens_are_checked_against_the_projects_public_key(monkeypatch):
    url = "https://project.supabase.co"
    monkeypatch.setenv("SUPABASE_URL", url)
    get_settings.cache_clear()
    key = ec.generate_private_key(ec.SECP256R1())
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=key.public_key()))
    monkeypatch.setattr(auth, "_signing_keys", lambda _: keys)
    claims = {"sub": "u", "aud": "authenticated", "iss": f"{url}/auth/v1", "exp": time() + 60}
    assert auth.verify(jwt.encode(claims, key, algorithm="ES256"))["sub"] == "u"
    with pytest.raises(jwt.InvalidIssuerError):
        auth.verify(jwt.encode({**claims, "iss": "https://other"}, key, algorithm="ES256"))
    get_settings.cache_clear()
