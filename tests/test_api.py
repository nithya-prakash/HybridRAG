import json

from httpx import ASGITransport, AsyncClient

from app import answer
from app.api import app


async def fake_stream(messages):
    yield "Laptops use full-disk encryption [1]."


async def test_upload_list_ask_delete(db, monkeypatch):
    monkeypatch.setattr(answer, "stream_tokens", fake_stream)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        upload = await client.post(
            "/documents",
            files={"file": ("../../policy.md", b"# Policy\n\nLaptops use full-disk encryption.")},
        )
        assert upload.status_code == 201
        assert upload.json()["filename"] == "policy.md"  # path parts are stripped

        listed = (await client.get("/documents")).json()
        assert [(d["filename"], d["chunks"]) for d in listed] == [("policy.md", 1)]

        response = await client.post("/ask", json={"question": "Do laptops use disk encryption?"})
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
        assert events[0] == {"type": "token", "text": "Laptops use full-disk encryption [1]."}
        assert events[-1]["type"] == "done"
        assert events[-1]["citations"][0]["filename"] == "policy.md"

        deleted = await client.delete(f"/documents/{upload.json()['id']}")
        assert deleted.status_code == 204
        assert (await client.get("/documents")).json() == []


async def test_rejects_unsupported_and_empty_files(db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        exe = await client.post("/documents", files={"file": ("tool.exe", b"MZ")})
        empty = await client.post("/documents", files={"file": ("empty.txt", b"\n\n")})
    assert exe.status_code == 415
    assert empty.status_code == 422


async def test_web_page_is_served():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "HybridRAG" in r.text
