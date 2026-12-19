from pathlib import Path
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend.app import COOKIE, create_app
from backend.db import closing_db, init_db, sync_root_account
from shared.acl import PASSWORD_HASHER, audit, check_access, normalize_path, validate_rule, verify_password

ORIGIN = "https://panel.test"
PERMS = {"create": True, "replace": True, "mkdir": True, "delete": False, "rename": True}


@pytest.fixture
def panel(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    root = tmp_path / "data"
    root.mkdir()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"schemaVersion": 1, "generatedAt": "", "competitions": []}))
    password = "test-only-existing-ftp-password"
    monkeypatch.setenv("FTP_USER", "admin")
    monkeypatch.setenv("FTP_PASSWORD", password)
    app = create_app(db, root, catalog, secure_cookie=True, origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, db, root, password


def login(client, password, username="admin"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["csrf_token"]}


def create_user(client, headers, username="publisher", role="ftp"):
    response = client.post("/api/users", headers=headers, json={
        "username": username, "display_name": "Publisher", "role": role,
    })
    assert response.status_code == 201, response.text
    return response.json()


def seed_legacy_user(db, username, role):
    """Pre-existing non-FTP users remain readable and administrable."""
    password = "test-only-existing-account-password"
    with closing_db(db) as conn:
        user_id = conn.execute(
            "INSERT INTO users(username,display_name,password_hash,role,active,created_at) VALUES(?,?,?,?,1,'now')",
            (username, username, PASSWORD_HASHER.hash(password), role),
        ).lastrowid
    return {"id": user_id, "password": password}


def create_rule(client, headers, user_id, pattern, scope, perms=PERMS, effect="allow"):
    response = client.post("/api/rules", headers=headers, json={
        "user_id": user_id, "scope_prefix": scope, "pattern": pattern,
        "permissions": perms, "effect": effect,
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_authentication_and_environment_root(panel):
    client, db, _, password = panel
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/publications").status_code == 401
    response = client.post("/api/auth/login", json={"username": "admin", "password": password})
    assert response.status_code == 200
    assert response.json()["user"]["is_root"] is True
    assert response.json()["user"]["role"] == "admin"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie
    headers = {"X-CSRF-Token": response.json()["csrf_token"]}
    assert client.get("/api/auth/me").json() == response.json()
    with closing_db(db) as conn:
        user = conn.execute("SELECT * FROM users").fetchone()
        assert user["password_hash"].startswith("$argon2id$")
        assert verify_password(user["password_hash"], password)
        session = conn.execute("SELECT * FROM sessions").fetchone()
        assert session["token_hash"] != client.cookies.get(COOKIE)
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1
        assert user["username"] == "admin"
        assert password not in user["password_hash"]
        original_hash = user["password_hash"]
    assert sync_root_account(db) == (1, "admin")
    with closing_db(db) as conn:
        assert conn.execute("SELECT password_hash FROM users").fetchone()[0] == original_hash
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/auth/me").status_code == 401


@pytest.mark.parametrize("username,password", [(None, "valid"), ("admin", None), ("", "valid"),
                                             ("admin", ""), ("admin", "   ")])
def test_startup_rejects_missing_credentials(tmp_path, monkeypatch, username, password):
    for key, value in [("FTP_USER", username), ("FTP_PASSWORD", password)]:
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    db = tmp_path / "panel.sqlite3"
    with pytest.raises(RuntimeError, match="FTP_(USER|PASSWORD)"):
        with TestClient(create_app(db, origin=ORIGIN), base_url=ORIGIN):
            pass
    assert not db.exists()


def test_existing_credentials_rotation_and_root_protection(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    username, old_password = "LegacyFTP", "old-test-only-ftp-password"
    monkeypatch.setenv("FTP_USER", username)
    monkeypatch.setenv("FTP_PASSWORD", old_password)
    app = create_app(db, origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        headers = login(client, old_password, username)
        root = client.get("/api/auth/me").json()["user"]
        root_id = root["id"]
        assert root["username"] == username
        assert root["is_root"] is True
        token = client.cookies.get(COOKIE)
        second_admin = seed_legacy_user(db, "second-admin", "admin")
        # Protection holds even if another administrator exists.
        with TestClient(app, base_url=ORIGIN) as other:
            other_headers = login(other, second_admin["password"], "second-admin")
            for patch in ({"active": False}, {"role": "viewer"}, {"display_name": "Changed"}):
                assert other.patch(f"/api/users/{root_id}", headers=other_headers, json=patch).status_code == 409
            assert other.post(f"/api/users/{root_id}/reset-password", headers=other_headers).status_code == 409
        assert client.delete(f"/api/users/{root_id}", headers=headers).status_code == 409
        assert client.post("/api/users", headers=headers, json={
            "username": username.lower(), "display_name": "Duplicate", "role": "ftp",
        }).status_code == 409
        assert client.post("/api/rules", headers=headers, json={
            "user_id": root_id, "scope_prefix": "/", "pattern": "^/.*$",
            "permissions": PERMS, "effect": "deny",
        }).status_code == 409
        for operation in PERMS:
            payload = {"username": username, "operation": operation, "path": "/2026/ANY/99/test.pdf"}
            if operation == "rename":
                payload["target_path"] = "/2027/OTHER/01/test.pdf"
            assert client.post("/api/access/check", headers=headers, json=payload).json() == {"allowed": True}
        assert client.post("/api/access/check", headers=headers, json={
            "username": username, "operation": "rename", "path": "/2026/ANY/99/test.pdf",
        }).json() == {"allowed": False}
    new_password = "new-test-only-ftp-password"
    monkeypatch.setenv("FTP_PASSWORD", new_password)
    with TestClient(create_app(db, origin=ORIGIN), base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, token)
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/login", json={"username": username, "password": old_password}).status_code == 401
        login(client, new_password, username)
        assert client.get("/api/auth/me").json()["user"]["id"] == root_id
        assert len(client.get("/api/users").json()) == 2
    with closing_db(db) as conn:
        user = conn.execute("SELECT * FROM users WHERE id=?", (root_id,)).fetchone()
        assert verify_password(user["password_hash"], new_password)
        assert not verify_password(user["password_hash"], old_password)
        assert all(new_password not in row["detail"] for row in conn.execute("SELECT detail FROM audit"))


def test_migrate_obsolete_generated_administrator(tmp_path, monkeypatch):
    db = tmp_path / "panel.sqlite3"
    init_db(db)
    old_password = "old-generated-test-only-secret"
    with closing_db(db) as conn:
        conn.execute("INSERT INTO users VALUES(1,'old-admin','Old admin',?,'admin',1,'now')",
                     (PASSWORD_HASHER.hash(old_password),))
        audit(conn, "old-admin", "bootstrap", source="panel")
    monkeypatch.setenv("FTP_USER", "configured-ftp")
    monkeypatch.setenv("FTP_PASSWORD", "configured-test-only-password")
    assert sync_root_account(db) == (1, "configured-ftp")
    with closing_db(db) as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1
        user = conn.execute("SELECT * FROM users").fetchone()
        assert user["username"] == "configured-ftp"
        assert not verify_password(user["password_hash"], old_password)


def test_roles_csrf_and_reset(panel):
    client, db, _, password = panel
    headers = login(client, password)
    payload = {"username": "operator", "display_name": "Operator", "role": "operator"}
    assert client.post("/api/users", json=payload).status_code == 403
    assert client.post("/api/users", json=payload, headers={**headers, "Origin": "https://evil.test"}).status_code == 403
    assert client.patch("/api/users/1", json={"active": False}, headers=headers).status_code == 409
    assert client.patch("/api/users/1", json={"role": "viewer"}, headers=headers).status_code == 409
    account = seed_legacy_user(db, "operator", "operator")
    assert "password" in account
    assert client.patch(f"/api/users/{account['id']}", json={"display_name": "New name"}, headers=headers).json()["display_name"] == "New name"
    assert all("password" not in row and "password_hash" not in row for row in client.get("/api/users").json())
    # Separate clients preserve administrator session while testing operator revocation.
    app = client.app
    with TestClient(app, base_url=ORIGIN) as operator:
        op_headers = login(operator, account["password"], "operator")
        assert operator.get("/api/publications").status_code == 200
        assert operator.post("/api/users", headers=op_headers, json=payload).status_code == 403
        new = client.post(f"/api/users/{account['id']}/reset-password", headers=headers).json()
        assert operator.get("/api/auth/me").status_code == 401
        assert operator.post("/api/auth/login", json={"username": "operator", "password": account["password"]}).status_code == 401
        assert new["password"] != account["password"]
        login(operator, new["password"], "operator")
        assert client.patch(f"/api/users/{account['id']}", headers=headers, json={"active": False}).status_code == 200
        assert operator.get("/api/auth/me").status_code == 401


def test_rule_api_and_ftp_shared_policy(panel):
    client, db, _, password = panel
    headers = login(client, password)
    user = create_user(client, headers)
    assert client.post("/api/auth/login", json={"username": user["username"], "password": user["password"]}).status_code == 401
    # Failed login leaves the administrator's prior session valid.
    scope = "/2026/GNP"
    rule = create_rule(client, headers, user["id"], "^/2026/GNP/[^/]+/.*$", scope)
    with closing_db(db) as conn:
        assert check_access(conn, "publisher", "create", "/2026/GNP/01/index.html")
        assert check_access(conn, "publisher", "mkdir", "/2026")
        assert check_access(conn, "publisher", "mkdir", "/2026/GNP/01")
        assert not check_access(conn, "publisher", "create", "/2026/GNPX/01/index.html")
        assert not check_access(conn, "publisher", "delete", "/2026/GNP/01/index.html")
        assert not check_access(conn, "publisher", "create", "/2026/GNP/../ART/01/index.html")
        assert not check_access(conn, "publisher", "rename", "/2026/GNP/01/a", "/2026/ART/01/a")
        assert check_access(conn, "publisher", "rename", "/2026/GNP/01/a", "/2026/GNP/02/a")
        assert check_access(conn, "publisher", "rename", "/2026/GNP/01/a", "/2026/GNP/01/b")
        audit(conn, "publisher", "create", "/2026/GNP/01/index.html", allowed=True)
    response = client.post("/api/access/check", headers=headers, json={
        "username": "publisher", "operation": "create", "path": "/2026/GNP/01/index.html",
    })
    assert response.json() == {"allowed": True}
    deny = create_rule(client, headers, user["id"], "^/2026/GNP/01/.*$", "/2026/GNP/01", effect="deny")
    with closing_db(db) as conn:
        assert not check_access(conn, "publisher", "create", "/2026/GNP/01/index.html")
        assert check_access(conn, "publisher", "create", "/2026/GNP/02/index.html")
    assert client.delete(f"/api/rules/{deny['id']}", headers=headers).status_code == 200
    assert client.patch(f"/api/rules/{rule['id']}", headers=headers, json={"permissions": {**PERMS, "create": False}}).status_code == 200
    with closing_db(db) as conn:
        assert not check_access(conn, "publisher", "create", "/2026/GNP/01/index.html")
    assert any(event["source"] == "ftp" for event in client.get("/api/audit").json())
    assert client.get("/api/rules").json()[0]["permissions"]["create"] is False


@pytest.mark.parametrize("pattern,scope,allowed,denied", [
    ("^/[0-9]{4}/GNP/[^/]+/.*$", "/", "/2027/GNP/03/x", "/2027/ART/03/x"),
    ("^/2026/[^/]+/[^/]+/.*$", "/2026", "/2026/ART/03/x", "/2027/ART/03/x"),
    ("^/[0-9]{4}/[^/]+/[^/]+/.*$", "/", "/2027/ART/03/x", "/other/ART/03/x"),
])
def test_wildcards(tmp_path, pattern, scope, allowed, denied):
    db = tmp_path / "db.sqlite"
    init_db(db)
    with closing_db(db) as conn:
        conn.execute("INSERT INTO users VALUES(1,'publisher','Publisher','unused','ftp',1,'now')")
        validated = validate_rule(scope, pattern, PERMS, "allow")
        conn.execute("INSERT INTO rules VALUES(1,1,?,?, 'allow',?,'now')",
                     (validated, pattern, json.dumps(PERMS)))
        assert check_access(conn, "publisher", "create", allowed)
        assert not check_access(conn, "publisher", "create", denied)
        assert not check_access(conn, "publisher", "create", "/.bash_history")
        conn.execute("UPDATE users SET active=0")
        assert not check_access(conn, "publisher", "create", allowed)


def test_pattern_rejection():
    for pattern in ["^/(a+)+$", "^/2026/(GNP|ART)/[^/]+/.*$", "^/2026/GNP/../.*$", "^/[0-9]{4}/GNP/[^/]+/.*"]:
        with pytest.raises(ValueError):
            validate_rule("/", pattern, PERMS, "allow")
    with pytest.raises(ValueError):
        validate_rule("/2026", "^/[0-9]{4}/GNP/[^/]+/.*$", PERMS, "allow")
    for path in ["/2026/../x", "/2026//x", "/2026/.hidden", "/2026\\x", "/2026/\x00x"]:
        with pytest.raises(ValueError):
            normalize_path(path)


def test_files_and_catalog(panel):
    client, _, root, password = panel
    login(client, password)
    folder = root / "2026"
    folder.mkdir()
    (folder / "test.pdf").write_bytes(b"abc")
    (folder / ".bash_history").write_text("private")
    try:
        (folder / "link").symlink_to(root.parent, target_is_directory=True)
    except OSError:
        pass
    assert client.get("/api/publications").json()["competitions"] == []
    files = client.get("/api/files", params={"path": "/2026"}).json()["files"]
    assert [(f["name"], f["size"]) for f in files] == [("test.pdf", 3)]
    assert client.get("/api/files", params={"path": "/2026/../.."}).status_code == 422
    assert client.get("/api/files", params={"path": "/2026/link"}).status_code == 404


def test_login_rate_limit_and_validation(panel):
    client, _, _, _ = panel
    for _ in range(8):
        result = client.post("/api/auth/login", json={"username": "missing", "password": "no"})
        assert result.status_code == 401
    assert client.post("/api/auth/login", json={"username": "missing", "password": "no"}).status_code == 429
    result = client.post("/api/auth/login", json={"username": "admin", "password": "a" * 300})
    assert result.status_code == 422
    assert "a" * 20 not in result.text

