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
from shared.acl import PASSWORD_HASHER, audit, check_access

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


def seed_legacy_account(db, username, role):
    with closing_db(db) as conn:
        user_id = conn.execute(
            "INSERT INTO users(username,display_name,password_hash,role,active,created_at) VALUES(?,?,?,?,1,'now')",
            (username, username, PASSWORD_HASHER.hash(PUBLISHER_PASSWORD), role),
        ).lastrowid
    return {"id": user_id}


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
    for role in ("viewer", "operator", "admin"):
        response = client.post("/api/users", json={**base, "role": role})
        assert response.status_code == 409
        assert response.json()["errors"] == [{"field": "role", "code": "invalid_value"}]
    viewer = seed_legacy_account(db, "test-viewer", "viewer")
    assert client.post("/api/rules", json=rule_body(viewer["id"], "/", "^/.*$")).status_code == 409
    publisher = create_account(client)
    for role in ("viewer", "operator", "admin"):
        response = client.patch(f"/api/users/{publisher['id']}", json={"role": role})
        assert response.status_code == 409
        assert response.json()["errors"] == [{"field": "role", "code": "invalid_value"}]
    assert next(u for u in client.get("/api/users").json() if u["id"] == publisher["id"])["role"] == "ftp"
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


def test_technical_audit_filter_before_pagination(live_panel):
    client, db, _, _ = live_panel
    with closing_db(db) as conn:
        visible = []
        technical = []
        for operation, source, allowed in [
            ("create", "ftp", True), ("list", "ftp", False),
            ("cwd", "ftp", False), ("read", "ftp", False),
            ("replace", "ftp", True), ("mkdir", "ftp", True),
            ("rename_from", "ftp", False), ("rename", "ftp", True),
            ("delete", "ftp", True), ("chmod", "ftp", True),
            ("login", "ftp", True), ("rule.update", "panel", True),
            ("list", "catalog", True),
        ]:
            visible.append(audit(conn, "publisher", operation, "/2026/GNP/01",
                                 source=source, allowed=allowed))
            for noise in ("list", "cwd", "read", "rename_from"):
                technical.append(audit(conn, "publisher", noise, "/2026/GNP/01",
                                       source="ftp", allowed=True))
        # A burst of technical operations must not crowd out meaningful events.
        for _ in range(110):
            technical.append(audit(conn, "publisher", "list", "/", source="ftp"))
        smoke = audit(conn, "smokeftps_test", "list", "/", source="ftp", allowed=False)
        total = conn.execute("SELECT count(*) FROM audit").fetchone()[0]

    collected = []
    params = {"limit": 4}
    for _ in range(4):
        response = client.get("/api/audit", params=params)
        assert response.status_code == 200
        page = response.json()
        assert len(page) == 4 or len(collected) + len(page) >= len(visible)
        collected.extend(row["id"] for row in page)
        if not page:
            break
        params["before_id"] = page[-1]["id"]
    assert collected[:len(visible)] == visible[::-1]
    assert len(collected) == len(set(collected))
    assert not set(collected).intersection(technical + [smoke])
    normal = client.get("/api/audit", params={"limit": 1000}).json()
    assert {row["operation"] for row in normal if not row["allowed"]} >= {"list", "cwd", "read", "rename_from"}

    diagnostic = client.get("/api/audit", params={"limit": 1000, "include_technical": "true"}).json()
    diagnostic_ids = {row["id"] for row in diagnostic}
    assert set(technical + visible) <= diagnostic_ids
    assert smoke not in diagnostic_ids
    tests_only = client.get("/api/audit", params={"limit": 1000, "include_tests": "true"}).json()
    assert smoke in {row["id"] for row in tests_only}
    assert not {row["id"] for row in tests_only}.intersection(technical)
    raw = client.get("/api/audit", params={
        "limit": 1000, "include_tests": "true", "include_technical": "true",
    }).json()
    assert len(raw) == total
    with closing_db(db) as conn:
        assert conn.execute("SELECT count(*) FROM audit").fetchone()[0] == total

    seed_legacy_account(db, "audit-viewer", "viewer")
    with httpx.Client(base_url=client.base_url, trust_env=False, timeout=10,
                      headers={"Origin": str(client.base_url).rstrip("/")}) as viewer:
        assert viewer.post("/api/auth/login", json={
            "username": "audit-viewer", "password": PUBLISHER_PASSWORD,
        }).status_code == 200
        assert viewer.get("/api/audit").status_code == 200
        assert viewer.get("/api/audit?include_technical=true").status_code == 403
        assert viewer.get("/api/audit?include_tests=true").status_code == 403


def test_last_publisher_from_completed_ftp_audit(live_panel):
    client, db, catalog, _ = live_panel
    data = json.loads(catalog.read_text(encoding="utf-8"))
    first = data["competitions"][0]
    data["competitions"].extend([
        {**first, "id": "2026/GNP & Ко/01.20", "code": "01.20",
         "url": "/2026/GNP%20%26%20%D0%9A%D0%BE/01.20/index.html"},
        {**first, "id": "2026/GNP & Ко/02", "code": "02",
         "url": "/2026/GNP%20%26%20%D0%9A%D0%BE/02/index.html",
         "last_publisher": "untrusted-catalog-field", "last_published_at": "bad"},
    ])
    catalog.write_text(json.dumps(data), encoding="utf-8")
    prefix = "/2026/GNP & Ко/01.2"
    with closing_db(db) as conn:
        audit(conn, "older-publisher", "create", prefix + "/index.html")
        latest_id = audit(conn, "actual-publisher", "replace", prefix + "/sub/results.html",
                          detail="legacy transfer complete")
        stamp = conn.execute("SELECT created_at FROM audit WHERE id=?", (latest_id,)).fetchone()[0]
        audit(conn, "other-meet", "create", prefix + "0/index.html")
        audit(conn, "denied-publisher", "replace", prefix + "/index.html", allowed=False)
        audit(conn, "read-only", "list", prefix)
        audit(conn, "rename-only", "rename", prefix + "/old", target_path=prefix + "/new")
        audit(conn, "metadata-only", "replace", prefix + "/index.html", detail="MFMT")
        audit(conn, "unfinished", "create", prefix + "/index.html", detail="legacy transfer started")
        audit(conn, "smokeftps_test", "replace", prefix + "/index.html")
        audit(conn, "test-path", "replace", prefix + "/SWIMTAB_TEST_fake/index.html")
        audit(conn, "non-ftp", "create", prefix + "/index.html", source="panel")
        audit(conn, "directory-only", "create", prefix)
        audit(conn, "unrelated", "create", "/2026/GNP & Ко/020/index.html")
    response = client.get("/api/publications")
    assert response.status_code == 200
    result = {entry["id"]: entry for entry in response.json()["competitions"]}
    assert result[first["id"]]["last_publisher"] == "actual-publisher"
    assert result[first["id"]]["last_published_at"] == stamp
    assert result["2026/GNP & Ко/01.20"]["last_publisher"] == "other-meet"
    assert result["2026/GNP & Ко/02"]["last_publisher"] is None
    assert result["2026/GNP & Ко/02"]["last_published_at"] is None
    assert "password" not in response.text


def test_last_server_change_follows_successful_ftp_file_operations(live_panel):
    client, db, catalog, _ = live_panel
    data = json.loads(catalog.read_text(encoding="utf-8"))
    first = data["competitions"][0]
    second = {**first, "id": "2026/GNP & Ко/02", "code": "02"}
    third = {**first, "id": "2027/GNP & Ко/03", "year": 2027, "code": "03"}
    data["competitions"] = [third, second, first]
    for row in data["competitions"]:
        # These fields must be generated from server audit, not the catalog.
        row.update(last_changed_at="2099-01-01", last_changed_by="untrusted",
                   last_change_id=999999)
    catalog.write_text(json.dumps(data), encoding="utf-8")
    first_path = "/2026/GNP & Ко/01.2"
    second_path = "/2026/GNP & Ко/02"
    third_path = "/2027/GNP & Ко/03"
    with closing_db(db) as conn:
        upload_id = audit(conn, "uploader", "replace", first_path + "/index.html",
                          detail="legacy transfer complete")
        upload_time = conn.execute("SELECT created_at FROM audit WHERE id=?", (upload_id,)).fetchone()[0]
        audit(conn, "unfinished", "replace", first_path + "/index.html",
              detail="legacy transfer started")
        audit(conn, "metadata", "replace", first_path + "/index.html", detail="MFMT")
        audit(conn, "reader", "read", first_path + "/index.html")
        audit(conn, "denied", "delete", first_path + "/index.html", allowed=False)
        # The most recent change is a deletion, but the latest upload remains
        # attributed to the actual uploader.
        deleted_id = audit(conn, "editor", "delete", first_path + "/old.html")
        deleted_time = conn.execute("SELECT created_at FROM audit WHERE id=?", (deleted_id,)).fetchone()[0]
        # Cross-competition rename is a change to both ends of a move.
        moved_id = audit(conn, "mover", "rename", first_path + "/new.html",
                         target_path=second_path + "/new.html")
        # Creating a subfolder is a change to the publication on the server.
        made_id = audit(conn, "folder-editor", "mkdir", third_path + "/assets")
        audit(conn, "smokeftps_test", "replace", third_path + "/index.html")
        audit(conn, "failed", "rename", third_path + "/a", target_path=second_path + "/b",
              allowed=False)
        audit(conn, "outside", "create", "/2027/GNP & Ко/030/index.html")

    response = client.get("/api/publications")
    assert response.status_code == 200
    result = {row["id"]: row for row in response.json()["competitions"]}
    first_result, second_result, third_result = (result[row["id"]] for row in (first, second, third))
    assert first_result["last_publisher"] == "uploader"
    assert first_result["last_published_at"] == upload_time
    assert first_result["last_changed_by"] == "mover"
    assert first_result["last_change_id"] == moved_id
    assert first_result["last_changed_at"] >= deleted_time
    assert second_result["last_publisher"] is None
    assert second_result["last_changed_by"] == "mover"
    assert second_result["last_change_id"] == moved_id
    assert third_result["last_publisher"] is None
    assert third_result["last_changed_by"] == "folder-editor"
    assert third_result["last_change_id"] == made_id
    assert third_result["last_changed_at"] is not None
    # Ordering can use a precise audit sequence even when timestamps tie.
    assert made_id > moved_id > deleted_id > upload_id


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

