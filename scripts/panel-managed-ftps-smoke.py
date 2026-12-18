#!/usr/bin/env python3
"""Production FTPS/ACL smoke test with isolated, self-cleaning test entries.

Run inside the FTP container (which already has FTP_USER/FTP_PASSWORD and the
private SQLite mount). Never prints passwords, cookies or certificate keys.
Only removes the uniquely generated test user and test publication directories.
"""

import io
import json
import os
import secrets
import shutil
import sqlite3
import ssl
from ftplib import FTP, FTP_TLS, error_perm
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


BASE = os.environ.get("PANEL_SMOKE_BASE", "https://panel.swimtab.ru").rstrip("/")
FTP_HOST = os.environ.get("PANEL_SMOKE_FTP_HOST", "panel.swimtab.ru")
ROOT = Path(os.environ.get("FTP_ROOT", "/srv/ftp"))
DB = os.environ.get("PANEL_DATABASE", "/state/panel.sqlite3")
PERMISSIONS = {key: True for key in ("create", "replace", "mkdir", "delete", "rename")}


class Panel:
    def __init__(self):
        self.cookie = None
        self.csrf = None

    def request(self, method, path, payload=None, expected_error=None):
        headers = {"Accept": "application/json"}
        if self.cookie:
            headers["Cookie"] = self.cookie
        if self.csrf and method not in {"GET", "HEAD"}:
            headers["X-CSRF-Token"] = self.csrf
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        request = Request(BASE + path, data=data, method=method, headers=headers)
        try:
            with urlopen(request, timeout=30) as response:
                result = json.loads(response.read())
                if path == "/api/auth/login":
                    from http.cookies import SimpleCookie
                    cookie = SimpleCookie()
                    cookie.load(response.headers["Set-Cookie"])
                    self.cookie = "swimtab_session=" + cookie["swimtab_session"].value
                    self.csrf = result["csrf_token"]
                return result
        except HTTPError as exc:
            if expected_error is not None and exc.code == expected_error:
                return json.loads(exc.read())
            raise AssertionError(f"Panel {method} {path}: HTTP {exc.code}") from None


def must_deny(call, label):
    try:
        call()
    except error_perm:
        return
    raise AssertionError(f"Unexpectedly permitted: {label}")


def main():
    original_user = os.environ.get("FTP_USER")
    original_password = os.environ.get("FTP_PASSWORD")
    if not original_user or not original_password or not Path(DB).is_file():
        raise RuntimeError("Existing panel credentials or database unavailable")
    token = secrets.token_hex(6)
    username = "smokeftps_" + token
    password = secrets.token_urlsafe(30)
    series_a, series_b = "SWIMTAB_TEST_A_" + token, "SWIMTAB_TEST_B_" + token
    rel_a = f"/2026/{series_a}/meet"
    rel_b = f"/2027/{series_b}/meet"
    year_2027_existed = (ROOT / "2027").exists()
    for year, series in (("2026", series_a), ("2027", series_b)):
        if (ROOT / year / series).exists():
            raise RuntimeError("Refusing to overwrite pre-existing test path")

    panel = Panel()
    user_id = None
    ftp = None
    success = False
    try:
        login = panel.request("POST", "/api/auth/login",
                              {"username": original_user, "password": original_password})
        assert login["user"]["is_root"] is True
        validation = panel.request("POST", "/api/users", {
            "username": "x", "display_name": "Temporary validation probe",
            "role": "ftp", "active": True, "password": password,
        }, expected_error=422)
        assert any(e.get("field") == "username" for e in validation.get("errors", [])), \
            "Invalid login did not receive a safe field-level explanation"
        print("Panel user creation validation: actionable field-level 422 — OK")
        created = panel.request("POST", "/api/users", {
            "username": username, "display_name": "Temporary FTPS smoke test",
            "role": "ftp", "active": True, "password": password,
        })
        user_id = created["id"]
        rule = panel.request("POST", "/api/rules", {
            "user_id": user_id, "scope_prefix": rel_a,
            "pattern": f"^/2026/{series_a}/meet/.*$",
            "effect": "allow", "permissions": PERMISSIONS,
        })

        # Plain FTP remains available to Splash, but MUST NOT admit managed users.
        plain = FTP()
        try:
            plain.connect("127.0.0.1", 21, timeout=15)
            must_deny(lambda: plain.login(username, password), "managed plain FTP login")
        finally:
            plain.close()

        # Certificate chain AND hostname are validated by the system trust store.
        ftp = FTP_TLS(context=ssl.create_default_context())
        ftp.connect(FTP_HOST, 21, timeout=20)
        ftp.login(username, password)
        must_deny(lambda: ftp.storbinary("STOR " + rel_a + "/no-prot.txt", io.BytesIO(b"x")),
                  "managed FTP data without PROT P")
        ftp.prot_p()
        ftp.cwd(rel_a)  # Splash-style CWD must create a permitted missing directory chain.
        ftp.storbinary("STOR original.txt", io.BytesIO(b"first"))
        ftp.storbinary("STOR original.txt", io.BytesIO(b"second"))
        ftp.rename("original.txt", "renamed.txt")
        content = []
        ftp.retrbinary("RETR renamed.txt", content.append)
        assert b"".join(content) == b"second"
        must_deny(lambda: ftp.storbinary(
            f"STOR /2026/{series_b}/meet/forbidden.txt", io.BytesIO(b"denied")),
                  "another series")
        ftp.delete("renamed.txt")
        assert not (ROOT / "2026" / series_a / "meet" / "renamed.txt").exists()
        print("Managed FTPS: trusted TLS, PROT P, CWD, create, replace, rename, read, delete — OK")
        print("Managed plain FTP and other-series writes denied — OK")

        # Dynamic ACL changes must affect an already authenticated FTP session.
        panel.request("DELETE", f"/api/rules/{rule['id']}")
        must_deny(lambda: ftp.storbinary("STOR after-revoke.txt", io.BytesIO(b"denied")),
                  "revoked access on existing connection")
        print("Managed ACL revocation without disconnect — OK")

        wildcard = panel.request("POST", "/api/rules", {
            "user_id": user_id, "scope_prefix": "/",
            "pattern": "^/[0-9]{4}/[^/]+/meet/.*$",
            "effect": "allow", "permissions": PERMISSIONS,
        })
        assert panel.request("POST", "/api/access/check", {
            "username": username, "operation": "create", "path": rel_b + "/test.txt",
        })["allowed"] is True
        ftp.cwd(rel_b)
        ftp.storbinary("STOR other-year.txt", io.BytesIO(b"any-year-any-series"))
        assert (ROOT / "2027" / series_b / "meet" / "other-year.txt").read_bytes() == b"any-year-any-series"
        panel.request("DELETE", f"/api/rules/{wildcard['id']}")
        must_deny(lambda: ftp.storbinary("STOR after-wildcard-revoke.txt", io.BytesIO(b"x")),
                  "revoked wildcard access")
        print("Managed FTP: any year / all series, and wildcard revocation — OK")

        visible_entries = panel.request("GET", "/api/audit?limit=200")
        assert not any(e["username"] == username for e in visible_entries), \
            "Test-generated events appeared in the normal audit view"
        entries = panel.request("GET", "/api/audit?limit=200&include_tests=true")
        own = [entry for entry in entries if entry["username"] == username and entry["source"] == "ftp"]
        assert any(entry["allowed"] for entry in own), "FTP successes missing from audit"
        assert any(not entry["allowed"] for entry in own), "FTP denials missing from audit"
        print("Panel audit: ordinary view excludes synthetic entries; full audit includes FTP allow/deny — OK")
        success = True
    finally:
        if ftp is not None:
            try:
                ftp.quit()
            except Exception:
                ftp.close()
        # Only the randomly generated directories are removed; never edit a
        # publication outside them or delete a pre-existing year's files.
        for year, series in (("2026", series_a), ("2027", series_b)):
            path = ROOT / year / series
            if path.exists():
                if path.is_symlink() or path.name != series or not series.startswith("SWIMTAB_TEST_"):
                    raise RuntimeError("Unsafe test cleanup path")
                shutil.rmtree(path)
        if not year_2027_existed:
            try:
                (ROOT / "2027").rmdir()  # only if empty; never delete existing results
            except OSError:
                pass
        removed_through_api = False
        if user_id is not None and panel.cookie:
            try:
                panel.request("DELETE", f"/api/users/{user_id}")
                removed_through_api = True
            except Exception:
                pass
        if user_id is not None and not removed_through_api:
            with sqlite3.connect(DB, timeout=15) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("DELETE FROM users WHERE id=? AND username=? AND role='ftp'",
                           (user_id, username))
                assert db.total_changes >= 1, "Temporary user cleanup failed"
        if panel.cookie:
            try:
                panel.request("POST", "/api/auth/logout")
            except Exception:
                pass
        print("Temporary FTP account, rules and publication directories: cleanup OK")
        if success and not removed_through_api:
            raise AssertionError("Panel failed to delete its test user through the API")
    if success:
        print("Production managed FTPS smoke: PASS")


if __name__ == "__main__":
    main()
