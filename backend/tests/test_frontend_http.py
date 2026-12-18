"""Regression coverage for desk/src/api.ts and LiveAccessMatrix.vue."""
import json
import socket
import threading
import time
from datetime import datetime

import httpx
import pytest
import uvicorn

from backend.app import create_app
from backend.db import closing_db
from shared.acl import audit, check_access

PASSWORD = "test-only-legacy-password"
PUBLISHER_PASSWORD = "test-only-new-publisher-password"
NEW_PASSWORD = "test-only-changed-password"
PERMISSIONS = {"create": True, "replace": True, "mkdir": True, "delete": False, "rename": False}


@pytest.fixture
def live_panel(tmp_path, monkeypatch):
    """Run a real loopback HTTP server; never connect to the production API."""
    monkeypatch.setenv("FTP_USER", "LegacyFTP")
    monkeypatch.setenv("FTP_PASSWORD", PASSWORD)
    root = tmp_path / "data"
    publication = root / "2026" / "GNP & Ко" / "01.2"
    publication.mkdir(parents=True)
    (publication / "index.html").write_text("<html>test</html>", encoding="utf-8")
    (publication / "sub").mkdir()
    (publication / ".internal").write_text("private", encoding="utf-8")
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "schemaVersion": 1, "generatedAt": "2026-12-18T10:00:00Z",
        "competitions": [{
            "id": "2026/GNP & Ко/01.2", "year": 2026, "series": "GNP & Ко",
            "code": "01.2", "title": "Проверка", "url": "/2026/GNP%20%26%20%D0%9A%D0%BE/01.2/index.html",
            "sessionDates": ["2026-12-18"], "sourceUpdatedAtLocal": None,
        }],
    }), encoding="utf-8")
    db = tmp_path / "panel.sqlite3"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    # Only loopback tests disable Secure; production defaults remain secure.
    app = create_app(db, root, catalog, secure_cookie=False, origin=origin)
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 10
        while not server.started and thread.is_alive() and time.monotonic() < until:
            time.sleep(0.02)
        assert server.started, "Local API failed to start"
        with httpx.Client(base_url=origin, timeout=10, trust_env=False,
                          headers={"Accept": "application/json", "Origin": origin}) as client:
            response = client.post("/api/auth/login", json={"username": "LegacyFTP", "password": PASSWORD})
            assert response.status_code == 200
            session = response.json()
            assert session["user"]["is_root"] is True
            client.headers["X-CSRF-Token"] = session["csrf_token"]
            yield client, db, catalog, root
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive(), "Local API failed to stop"


def create_account(client, username="Publisher-One", role="ftp"):
    response = client.post("/api/users", json={
        "display_name": "Секретарь", "role": role, "active": True,
        "username": username, "password": PUBLISHER_PASSWORD,
    })
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["username"] == username
    assert "password" not in data and "password_hash" not in data
    return data


def rule_body(user_id, prefix, pattern, effect="allow"):
    return {"user_id": user_id, "scope_prefix": prefix, "pattern": pattern,
            "effect": effect, "permissions": dict(PERMISSIONS)}


def test_exact_frontend_http_contract(live_panel):
    client, db, catalog, root = live_panel
    account = create_account(client)
    user_id = account["id"]
    response = client.patch(f"/api/users/{user_id}", json={
        "display_name": "Секретарь серии", "role": "ftp", "active": True,
    })
    assert response.status_code == 200
    assert response.json()["display_name"] == "Секретарь серии"
    assert client.post(f"/api/users/{user_id}/reset-password", json={"password": NEW_PASSWORD}).status_code == 200
    assert "password" not in client.get("/api/users").text
    for prefix, pattern in [
        ("/", "^/[0-9]{4}/[^/]+/[^/]+/.*$"),
        ("/", "^/[0-9]{4}/GNP & Ко/[^/]+/.*$"),
        ("/2026", "^/2026/[^/]+/[^/]+/.*$"),
        ("/2026/GNP & Ко/01.2", r"^/2026/GNP & Ко/01\.2/.*$"),
    ]:
        response = client.post("/api/rules", json=rule_body(user_id, prefix, pattern))
        assert response.status_code == 201, response.text
        rule = response.json()
        assert rule["scope_prefix"] == prefix
        assert rule["pattern"] == pattern
        assert rule["permissions"] == PERMISSIONS
        updated = {**PERMISSIONS, "delete": True}
        response = client.patch(f"/api/rules/{rule['id']}", json={"permissions": updated})
        assert response.status_code == 200
        assert response.json()["permissions"] == updated
    # JS permits string IDs; exact decimal strings are accepted, booleans and floats are not.
    response = client.post("/api/rules", json=rule_body(str(user_id), "/", r"^/\d{4}/[^/]+/[^/]+/.*$"))
    assert response.status_code == 201
    rule_id = response.json()["id"]
    assert client.delete(f"/api/rules/{rule_id}").status_code == 200
    assert client.patch(f"/api/users/{user_id}", json={"role": "viewer"}).status_code == 409
    assert client.patch(f"/api/users/{user_id}", json={"active": False}).status_code == 200
    with closing_db(db) as conn:
        assert not check_access(conn, account["username"], "create", "/2026/GNP & Ко/01.2/a")
    assert client.patch(f"/api/users/{user_id}", json={"active": True}).status_code == 200
    response = client.post("/api/access/check", json={"username": account["username"],
                            "operation": "create", "path": "/2026/GNP & Ко/01.2/a"})
    assert response.json() == {"allowed": True}
    publications = client.get("/api/publications").json()
    assert publications["competitions"][0]["id"] == "2026/GNP & Ко/01.2"
    listing = client.get("/api/files", params={"path": "/2026/GNP & Ко/01.2"}).json()
    assert [(item["name"], item["type"]) for item in listing["files"]] == [("sub", "directory"), ("index.html", "file")]
    assert client.get("/api/files", params={"path": "/2026/../x"}).status_code == 422
    assert client.get("/api/files", params={"path": "/missing"}).status_code == 404
    assert client.delete(f"/api/users/{user_id}").status_code == 200
    assert all(r["user_id"] != user_id for r in client.get("/api/rules").json())
    assert all(u["id"] != user_id for u in client.get("/api/users").json())
    assert client.patch(f"/api/users/{user_id}", json={"active": True}).status_code == 404
    new_account = create_account(client)
    assert new_account["id"] > user_id
    new_rule = client.post("/api/rules", json=rule_body(new_account["id"], "/", "^/.*$")).json()
    assert new_rule["id"] > rule_id
    catalog.write_text('{"schemaVersion":1,"generatedAt":"","competitions":[{}]}', encoding="utf-8")
    assert client.get("/api/publications").status_code == 503
    assert client.get("/api/publications").json()["detail"]


def test_invalid_fields_and_role_contract(live_panel):
    client, db, _, _ = live_panel
    base = {"display_name": "Секретарь", "username": "publisher",
            "password": PUBLISHER_PASSWORD, "role": "ftp", "active": True}
    for field, value, code in [
        ("username", "Иван", "invalid_format"),
        ("username", "a", "invalid_format"),
        ("username", "name.with.dot", "invalid_format"),
        ("username", "two words", "invalid_format"),
        ("display_name", "  ", "invalid_value"),
        ("password", "SECRET", "too_short"),
        ("password", " " * 16, "invalid_value"),
        ("role", "unknown", "invalid_value"),
        ("active", "true", "invalid_type"),
    ]:
        response = client.post("/api/users", json={**base, field: value})
        assert response.status_code == 422, response.text
        assert {"field": field, "code": code} in response.json()["errors"], response.text
        assert isinstance(response.json()["detail"], str)
        assert "SECRET" not in response.text and PUBLISHER_PASSWORD not in response.text
        assert response.headers["cache-control"] == "no-store"
    response = client.post("/api/users", json={**base, "password_DO_NOT_ECHO": "secret-value"})
    assert response.status_code == 422
    assert response.json()["errors"] == [{"field": "body", "code": "unknown_field"}]
    assert "password_DO_NOT_ECHO" not in response.text and "secret-value" not in response.text
    viewer = create_account(client, "test-viewer", "viewer")
    assert client.post("/api/rules", json=rule_body(viewer["id"], "/", "^/.*$")).status_code == 409
    publisher = create_account(client)
    for invalid_id in [True, 1.5, 2**64, "not-an-id"]:
        response = client.post("/api/rules", json=rule_body(invalid_id, "/", "^/.*$"))
        assert response.status_code == 422
        assert response.json()["errors"][0]["field"] == "user_id"
    response = client.post("/api/rules", json=rule_body(publisher["id"], "/", "^/(a+)+$"))
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "pattern"
    response = client.post("/api/rules", json=rule_body(publisher["id"], "/2026/GNP", "^/2026/ART/[^/]+/.*$"))
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "scope_prefix"
    assert client.delete("/api/users/9223372036854775808").status_code == 422
    assert client.delete("/api/users/0").status_code == 422


def test_smoke_audit_filter_and_pagination(live_panel):
    client, db, _, _ = live_panel
    with closing_db(db) as conn:
        ids = []
        ids.append(audit(conn, "real-publisher", "create", "/2026/GNP/01/index.html"))
        audit(conn, "smokeftps_test", "login", allowed=False)
        audit(conn, "LegacyFTP", "create", "/.swimtab-smoke-test/index.html")
        audit(conn, "LegacyFTP", "create", "/2026/SWIMTAB_TEST_123/01/index.html")
        audit(conn, "LegacyFTP", "rename", "/2026/GNP/01/index.html",
              target_path="/2026/SWIMTAB_TEST_321/01/index.html")
        audit(conn, "LegacyFTP", "user.create", detail="User smokeftps_test created", source="panel")
        ids.append(audit(conn, "real-publisher", "delete", "/2026/GNP/01/index.html", allowed=False))
        audit(conn, "smokeftps_test", "replace", allowed=False)
        ids.append(audit(conn, "real-publisher", "rename", "/2026/GNP/01/a",
                         target_path="/2026/GNP/01/b", detail="Ordinary event"))
        total = conn.execute("SELECT count(*) FROM audit").fetchone()[0]
    recent = client.get("/api/audit", params={"limit": 2}).json()
    assert [event["id"] for event in recent] == ids[1:][::-1]
    assert recent[1]["allowed"] is False
    assert datetime.fromisoformat(recent[0]["created_at"])
    older = client.get("/api/audit", params={"limit": 1, "before_id": recent[-1]["id"]}).json()
    assert older[0]["id"] == ids[0]
    raw = client.get("/api/audit", params={"include_tests": "true", "limit": 1000}).json()
    assert len(raw) == total
    assert any(event["username"] == "smokeftps_test" for event in raw)
    with closing_db(db) as conn:
        assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == total


def test_scoped_deny_and_literal_wildcard_are_distinct(live_panel):
    client, db, _, _ = live_panel
    user = create_account(client)
    for prefix, pattern, effect in [
        ("/2026/ART", "^/2026/ART/[^/]+/.*$", "allow"),
        ("/2026/GNP/01", "^/2026/GNP/01/.*$", "deny"),
        ("/2026", r"^/2026/\[0-9\]\{4\}/[^/]+/.*$", "allow"),
    ]:
        response = client.post("/api/rules", json=rule_body(user["id"], prefix, pattern, effect))
        assert response.status_code == 201, response.text
    with closing_db(db) as conn:
        assert check_access(conn, user["username"], "mkdir", "/2026")
        assert check_access(conn, user["username"], "mkdir", "/2026/ART/01")
        assert not check_access(conn, user["username"], "mkdir", "/2026/GNP/01")
        assert check_access(conn, user["username"], "create", "/2026/[0-9]{4}/01/a")
        assert not check_access(conn, user["username"], "create", "/2026/1234/01/a")

