"""Loopback-only test server. Serves the built desk and the actual FastAPI API.

All DB, catalog, and publication paths are disposable fixture paths provided by
the test runner. This process never reads the repository .env or live data.
"""
import json
import os
from pathlib import Path
import sys

import uvicorn
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from backend.app import create_app
from backend.db import sync_root_account, closing_db
from shared.acl import audit

fixture = Path(sys.argv[1]).resolve()
port = int(sys.argv[2])
public = fixture / "public"
catalog = fixture / "catalog.json"
db = fixture / "state.sqlite3"
assert fixture.name.startswith("swimtab-desk-qa-"), "Refusing to use a non-test fixture"
assert os.environ["FTP_USER"] == "qa-local-admin", "Refusing to use a non-test admin"
competitions = [
    {"id": "2027/KIS/01", "year": 2027, "series": "KIS", "code": "01",
     "title": "Кисловодск", "url": "/2027/KIS/01/index.html",
     "sessionDates": [], "sourceUpdatedAtLocal": None},
    {"id": "2026/GNP/03", "year": 2026, "series": "GNP", "code": "03",
     "title": "Первенство ГНП", "url": "/2026/GNP/03/index.html",
     "sessionDates": [], "sourceUpdatedAtLocal": None},
]
for competition in competitions:
    directory = public / competition["id"]
    directory.mkdir(parents=True)
    (directory / "index.html").write_text("<html>fixture</html>", encoding="utf-8")
protocols = public / "2026/GNP/03/protocols"
protocols.mkdir()
(protocols / "result #1.html").write_text("fixture", encoding="utf-8")
catalog.write_text(json.dumps({"schemaVersion": 1, "generatedAt": "2026-12-18T16:00:00Z",
                               "competitions": competitions}, ensure_ascii=False), encoding="utf-8")
sync_root_account(db)
with closing_db(db) as conn:
    audit(conn, "older-uploader", "create", "/2027/KIS/01/index.html",
          detail="legacy transfer complete", source="ftp")
    for i in range(110):
        audit(conn, "fixture-ftp", "replace", f"/2026/GNP/03/file-{i}.html",
              allowed=i % 2 == 0, detail="" if i % 2 == 0 else "Fixture audit", source="ftp")
    audit(conn, "fixture-editor", "delete", "/2026/GNP/03/obsolete.html", source="ftp")
    audit(conn, "smokeftps_fixture", "replace", "/2026/GNP/03/smoke.html", allowed=False, source="ftp")
app = create_app(db_path=db, public_root=public, catalog_path=catalog,
                 secure_cookie=False, origin=f"http://127.0.0.1:{port}")
app.mount("/", StaticFiles(directory=ROOT / "desk/dist", html=True), name="desk")
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", access_log=False)
