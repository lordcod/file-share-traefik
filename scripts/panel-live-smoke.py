#!/usr/bin/env python3
"""Check a running panel-api from inside its container without printing secrets.

Run with: docker compose exec -T panel-api python /tmp/panel-live-smoke.py
Or use FTP container to validate the public HTTPS path end-to-end:
    docker exec -e PANEL_SMOKE_BASE=https://panel.swimtab.ru file-share-ftp \
      python /tmp/panel-live-smoke.py
Requires the container's existing FTP_USER and FTP_PASSWORD environment.
Only reads endpoint data, performs one login, and logs out afterward.
"""

import json
import os
from http.cookies import SimpleCookie
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE = os.getenv("PANEL_SMOKE_BASE", "http://127.0.0.1:8000").rstrip("/")


def get(path, cookie=None):
    headers = {"Accept": "application/json"}
    if cookie:
        headers["Cookie"] = cookie
    try:
        with urlopen(Request(BASE + path, headers=headers), timeout=10) as response:
            return response.status, json.loads(response.read()), response.headers
    except HTTPError as exc:
        return exc.code, None, exc.headers


def main():
    username, password = os.environ.get("FTP_USER"), os.environ.get("FTP_PASSWORD")
    if not username or not password:
        raise RuntimeError("FTP credentials are not configured in the API container")

    status, health, _ = get("/api/health")
    assert status == 200 and health == {"status": "ok"}, "API unavailable"
    assert get("/api/users")[0] == 401, "Anonymous users should be denied"

    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    request = Request(BASE + "/api/auth/login", data=payload, method="POST",
                      headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        assert response.status == 200, "Primary login rejected"
        login = json.loads(response.read())
        header = response.headers.get("Set-Cookie", "")
    assert login["user"]["is_root"] is True
    assert login["user"]["username"].casefold() == username.casefold()
    assert all(flag in header for flag in ("HttpOnly", "Secure", "SameSite=strict")), "Cookie not hardened"
    cookies = SimpleCookie()
    cookies.load(header)
    cookie = "swimtab_session=" + cookies["swimtab_session"].value
    me_status, me, _ = get("/api/auth/me", cookie)
    assert me_status == 200 and me["user"]["is_root"] is True
    assert get("/api/users", cookie)[0] == 200
    assert get("/api/rules", cookie)[0] == 200
    assert get("/api/audit", cookie)[0] == 200
    catalog_status, catalog, _ = get("/api/publications", cookie)
    assert catalog_status == 200 and isinstance(catalog.get("competitions"), list)
    assert catalog["competitions"], "Published competitions should be listed"
    assert all("last_publisher" in competition and "last_published_at" in competition
               for competition in catalog["competitions"]), "Last FTP publisher fields missing"
    attributed = sum(bool(competition["last_publisher"]) for competition in catalog["competitions"])
    assert all("last_changed_at" in competition and "last_change_id" in competition
               and "last_changed_by" in competition for competition in catalog["competitions"]), \
        "Last server-side FTP change fields missing"
    changed = [competition for competition in catalog["competitions"] if competition["last_change_id"] is not None]
    assert all(isinstance(competition["last_change_id"], int)
               and competition["last_changed_at"] for competition in changed), \
        "Server-side change sort metadata invalid"
    audit_status, events, _ = get("/api/audit?limit=100", cookie)
    assert audit_status == 200 and isinstance(events, list)
    assert not any(event.get("source") == "ftp" and event.get("allowed") is True
                   and event.get("operation") in {"list", "cwd", "read", "rename_from"}
                   for event in events), "Technical FTP operations leaked into ordinary journal"
    assert get("/api/files?path=%2F", cookie)[0] == 200
    for competition in catalog["competitions"][:5]:
        path = "/" + competition["id"]
        file_status, content, _ = get("/api/files?path=" + quote(path, safe=""), cookie)
        assert file_status == 200 and content.get("path") == path, "Publication file listing unavailable"
        assert any(file.get("name") == "index.html" for file in content.get("files", [])), \
            "Publication index missing from file listing"

    request = Request(BASE + "/api/auth/logout", method="POST",
                      headers={"Cookie": cookie, "X-CSRF-Token": login["csrf_token"]})
    with urlopen(request, timeout=10) as response:
        assert response.status == 200
    assert get("/api/auth/me", cookie)[0] == 401, "Session was not revoked"

    print("Panel API: primary FTP credentials accepted as protected admin")
    print(f"Last FTP publisher metadata: {attributed}/{len(catalog['competitions'])} competition(s) attributed")
    print(f"Last FTP server changes: {len(changed)}/{len(catalog['competitions'])} competition(s) dated from audit")
    print("Session cookie: Secure, HttpOnly, SameSite=strict")
    print("Anonymous denial / protected API / catalog / root and publication files / logout: OK")


if __name__ == "__main__":
    main()
