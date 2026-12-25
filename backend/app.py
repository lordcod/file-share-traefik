import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import stat
import time
import unicodedata
from urllib.parse import quote
from threading import BoundedSemaphore
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field

from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.db import allocate_id, database_path, sync_root_account, closing_db, write_transaction
from backend.models import MAX_ID, AccessCheck, Login, PasswordReset, RuleCreate, RulePatch, UserCreate, UserPatch
from backend.errors import PolicyValidationError, policy_response, response_error, validation_response
from backend.athlete_pages import build_html, decode_request, parse_lenex, publication_location, write_page
from backend.athlete_pages.live_info import normalize_live_info
from backend.athlete_pages.reviews import ReviewStore
from backend.athlete_pages.storage import publish_snapshot, read_publication
from backend.athlete_pages.standings import optional_tables
from shared.acl import PASSWORD_HASHER, audit, check_access, normalize_path, utc_now, validate_rule, verify_password

SESSION_SECONDS = 12 * 60 * 60
LIVE_CONNECT_SECONDS = 180
LOGIN_WINDOW = 5 * 60
COOKIE = "swimtab_session"
MAX_BODY_BYTES = 65536
MAX_ATHLETES_BODY_BYTES = 21 * 1024 * 1024
AUDIT_SMOKE = """(
    substr(username,1,10)='smokeftps_'
    OR substr(path,1,16)='/.swimtab-smoke-'
    OR instr(path,'/SWIMTAB_TEST_')>0
    OR substr(coalesce(target_path,''),1,16)='/.swimtab-smoke-'
    OR instr(coalesce(target_path,''),'/SWIMTAB_TEST_')>0
    OR (source='panel' AND operation IN (
        'user.create','user.update','user.delete','user.password_reset',
        'rule.create','rule.update','rule.delete'
    ) AND (instr(coalesce(detail,''),'smokeftps_')>0
           OR instr(coalesce(detail,''),'SWIMTAB_TEST_')>0))
)"""


class LimitedRequestBody:
    """Bound JSON request bodies even when Content-Length is absent."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PATCH", "PUT", "DELETE"}:
            await self.app(scope, receive, send)
            return
        limit = MAX_ATHLETES_BODY_BYTES if scope.get('path') in {
            '/api/athletes/check', '/api/athletes/live/sync'} else MAX_BODY_BYTES
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                await response_error(413, "Request too large")(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class AthletesFile(BaseModel):
    publication_id: str = Field(max_length=512)
    filename: str = Field(max_length=220)
    content_base64: str


class AthletesPublish(BaseModel):
    publication_id: str = Field(max_length=512)
    review_id: str = Field(pattern=r'^[A-Za-z0-9_-]{32}$')


class LiveTarget(BaseModel):
    publication_id: str = Field(max_length=512)


class LiveToken(LiveTarget):
    expected_name: str = Field(min_length=1, max_length=512)


class LiveConnect(LiveTarget):
    model_config = ConfigDict(extra='forbid')
    expected_name: str | None = Field(default=None, min_length=1, max_length=512)


class LiveConnectTicket(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ticket: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    current_token: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{43}$')


class LiveClaimTicket(LiveConnectTicket):
    confirm_replace: bool = Field(default=False, strict=True)


class LiveSync(LiveTarget):
    resources: dict[str, object] = Field(max_length=5000)


def normalized_meet_name(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value or '')).casefold().split())


def live_identity(resources):
    """Stable general identity; sessions, dates, programme and heats can change.

    The optional meet number is pinned separately in the token record so a
    source that does not supply it can still be checked by name/city. Whenever
    both the old and new sources supply it, the numbers must match.
    """
    g = resources.get('/globals')
    if not isinstance(g, dict) or not normalized_meet_name(g.get('name')):
        raise ValueError('Live Info не содержит названия соревнования.')
    return 'v2:' + digest(json.dumps(
        [normalized_meet_name(g.get('name')), normalized_meet_name(g.get('city'))],
        ensure_ascii=False, separators=(',', ':')))


def live_meet_number(resources):
    return normalized_meet_name(resources['/globals'].get('number'))


def legacy_live_identity(resources):
    """The exact hash formula used before stable identity; never rewrite it.

    Required only to prove that an existing legacy bound key still belongs to
    the same source while migrating to the general, session-independent hash.
    """
    g = resources['/globals']
    sessions = g.get('sessions')
    if not isinstance(sessions, list) or not sessions:
        raise ValueError('Live Info не содержит сессий.')
    dates = sorted({date.fromisoformat(s['date']).isoformat() for s in sessions})
    groups = resources.get('/events/bysession')
    group_sessions = groups.get('sessions', []) if isinstance(groups, dict) else []
    first_group = min(group_sessions, key=lambda s: (s.get('date', ''), int(s.get('number', 0)))) if group_sessions else {}
    identity = [normalized_meet_name(g.get('name')), normalized_meet_name(g.get('city')),
                str(g.get('number') or ''), dates[0], str(first_group.get('id') or '')]
    return digest(json.dumps(identity, ensure_ascii=False, separators=(',', ':')))


def legacy_live_identity_from_publication(public_root, publication_id, resources, previous_hash):
    """Prove an old bind against the last *published* Live Info snapshot.

    Old hashes included the earliest date and first session ID. Both may have
    changed in the current Live Info, so reconstruct the old hash from the
    actual snapshot previously published under this token. Never migrate from
    an unrelated LENEX snapshot, a name-only guess or malformed public data.
    The optional number cannot be recovered from the public model, so use the
    current number alone. Never guess a different historical number.
    """
    try:
        stored = read_publication(public_root, publication_id)
        if not stored or stored.get('source') != 'live-info':
            return False
        snapshot = stored['snapshot']
        encoded = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
        expected_revision = hashlib.sha256(b'live-info\0' + encoded).hexdigest()
        if not hmac.compare_digest(stored['revision'], expected_revision):
            return False
        meet, sessions = snapshot['meet'], snapshot['sessions']
        general = resources['/globals']
        old_name, old_city = normalized_meet_name(meet['name']), normalized_meet_name(meet.get('city'))
        if not old_name or old_name != normalized_meet_name(general.get('name')) or old_city != normalized_meet_name(general.get('city')):
            return False
        if not isinstance(sessions, list) or not sessions:
            return False
        earliest = min(date.fromisoformat(session['date']).isoformat() for session in sessions)
        # Some older Live Info builds omitted /events/bysession; in that case
        # the historical first group was ''. Otherwise use the original
        # earliest group, *not* the newly edited sessions from the source.
        original_first = min(sessions, key=lambda s: (s['date'], int(s['num'])))
        previous_session_ids = {str(original_first.get('id') or ''), ''}
        number = str(general.get('number') or '')
        for session_id in previous_session_ids:
            parts = [old_name, old_city, number, earliest, session_id]
            candidate = digest(json.dumps(parts, ensure_ascii=False, separators=(',', ':')))
            if hmac.compare_digest(candidate, previous_hash):
                return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False
    return False


def published_live_dates(public_root, publication_id):
    """Verified previous Live Info dates, only for upgrading old token rows."""
    try:
        stored = read_publication(public_root, publication_id)
        if not stored or stored.get('source') != 'live-info':
            return set()
        snapshot = stored['snapshot']
        encoded = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
        expected = hashlib.sha256(b'live-info\0' + encoded).hexdigest()
        if not hmac.compare_digest(stored['revision'], expected):
            return set()
        return {date.fromisoformat(session['date']).isoformat() for session in snapshot['sessions']}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return set()


def verified_live_identity(token, resources, stable_hash, meet_number, current_dates, public_root, publication_id):
    """Authorize a same-meet update without treating schedule changes as re-pairing."""
    bound = token['identity_hash']
    if not bound:
        return
    number_proven = False
    if bound == stable_hash:
        pinned_number = token['identity_number']
        if pinned_number and meet_number and pinned_number != meet_number:
            error(409, 'Номер соревнования изменился. Нужна повторная привязка.')
        number_proven = bool(pinned_number and meet_number and pinned_number == meet_number)
    elif re.fullmatch(r'[0-9a-f]{64}', bound):
        # Legacy hashes are unversioned. A matching old hash or a
        # cryptographically reconstructed published snapshot proves identity.
        if (not hmac.compare_digest(bound, legacy_live_identity(resources))
                and not legacy_live_identity_from_publication(public_root, publication_id, resources, bound)):
            error(409, 'Идентификатор соревнования изменился. Нужна повторная привязка.')
        number_proven = bool(meet_number)  # Its original value is part of the proven old hash.
    else:
        error(409, 'Идентификатор соревнования изменился. Нужна повторная привязка.')
    # A name+city can be reused by an annual series. A disjoint set of dates
    # therefore requires the same nonempty meet number. Otherwise require
    # continuity with the last published sessions as well as catalogue overlap.
    previous_dates = set(json.loads(token['identity_dates']))
    if not previous_dates:
        previous_dates = published_live_dates(public_root, publication_id)
    if previous_dates and previous_dates.isdisjoint(current_dates) and not number_proven:
        error(409, 'Даты полностью изменились. Для перепривязки проверьте соревнование в панели.')


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def public_user(row, root_id):
    return {
        "id": row["id"], "username": row["username"], "display_name": row["display_name"],
        "role": row["role"], "active": bool(row["active"]), "created_at": row["created_at"],
        "is_root": row["id"] == root_id,
    }


def public_rule(row):
    result = dict(row)
    result["permissions"] = json.loads(row["permissions"])
    return result


def valid_competition(entry):
    """Validate the exact catalog shape consumed by desk/src/catalog.ts."""
    if not isinstance(entry, dict):
        return False
    try:
        year, series, code = entry["id"].split("/")
        if not re.fullmatch(r"[0-9]{4}", year) or normalize_path("/" + entry["id"]) != "/" + entry["id"]:
            return False
        if type(entry["year"]) is not int or entry["year"] != int(year):
            return False
        if entry["series"] != series or entry["code"] != code:
            return False
        if not isinstance(entry["title"], str) or not isinstance(entry["url"], str):
            return False
        if not isinstance(entry["sessionDates"], list) or not all(isinstance(d, str) for d in entry["sessionDates"]):
            return False
        if entry["sourceUpdatedAtLocal"] is not None and not isinstance(entry["sourceUpdatedAtLocal"], str):
            return False
        # Reject malformed Unicode before JSON serialization to the browser.
        json.dumps(entry, ensure_ascii=False).encode("utf-8")
        return True
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def attach_last_publishers(conn, competitions):
    """Attach last real server-side publication changes, not Splash HTML dates.

    A file upload changes publication content, as do an FTP delete, rename or
    new directory. FTP listing/reading and MFMT (which can carry source file
    timestamps) are deliberately not publication updates. Audit ids break
    same-second ties in the UI and preserve the actual operation order.
    """
    needing_upload = {}
    needing_change = {}
    for entry in competitions:
        entry["last_publisher"] = None
        entry["last_published_at"] = None
        entry["last_changed_at"] = None
        entry["last_changed_by"] = None
        entry["last_change_id"] = None
        needing_upload.setdefault(entry["id"], []).append(entry)
        needing_change.setdefault(entry["id"], []).append(entry)
    if not needing_upload:
        return
    # One descending scan for all competitions. The FTP server logs a
    # successfully finished transfer separately from its setup; incomplete
    # uploads and metadata-only MFMT records must not count as recent changes.
    rows = conn.execute(
        f"""SELECT id,username,operation,path,target_path,detail,created_at FROM audit
            WHERE source='ftp' AND allowed=1
            AND operation IN ('create','replace','delete','rename','mkdir')
            AND NOT {AUDIT_SMOKE}
            ORDER BY id DESC"""
    )
    for row in rows:
        upload = (row["operation"] in ("create", "replace")
                  and row["detail"] in ("", "legacy transfer complete", "legacy unique upload"))
        if row["operation"] in ("create", "replace") and not upload:
            continue
        paths = [row["path"]]
        if row["operation"] == "rename" and row["target_path"]:
            paths.append(row["target_path"])
        seen = set()
        for path in paths:
            try:
                if not path or not path.startswith("/") or normalize_path(path) != path:
                    continue
            except ValueError:
                continue
            parts = path[1:].split("/")
            if len(parts) < (4 if upload else 3):
                continue
            competition_id = "/".join(parts[:3])
            if competition_id in seen:
                continue
            seen.add(competition_id)
            for entry in needing_change.pop(competition_id, []):
                entry["last_changed_at"] = row["created_at"]
                entry["last_changed_by"] = row["username"] or None
                entry["last_change_id"] = row["id"]
            if upload:
                for entry in needing_upload.pop(competition_id, []):
                    entry["last_publisher"] = row["username"] or None
                    entry["last_published_at"] = row["created_at"]
        if not needing_upload and not needing_change:
            break


def error(status, detail):
    raise HTTPException(status_code=status, detail=detail)


def create_app(db_path=None, public_root=None, catalog_path=None, secure_cookie=None, origin=None, trust_proxy=None):
    db_path = str(db_path or database_path())
    public_root = Path(public_root or os.getenv("PANEL_PUBLIC_ROOT", "/srv/ftp"))
    catalog_path = Path(catalog_path or os.getenv("PANEL_CATALOG_PATH", "/srv/catalog/catalog.json"))
    secure_cookie = os.getenv("PANEL_SECURE_COOKIE", "1") != "0" if secure_cookie is None else secure_cookie
    origin = origin or os.getenv("PANEL_ORIGIN", "https://panel.swimtab.ru")
    trust_proxy = os.getenv("PANEL_TRUST_PROXY", "0") == "1" if trust_proxy is None else trust_proxy
    password_slots = BoundedSemaphore(2)
    athlete_parse_slots = BoundedSemaphore(2)
    athlete_reviews = ReviewStore()

    @asynccontextmanager
    async def lifespan(app):
        app.state.root_id, app.state.root_username = await run_in_threadpool(sync_root_account, db_path)
        app.state.dummy_hash = await run_in_threadpool(PASSWORD_HASHER.hash, secrets.token_urlsafe(32))
        yield

    app = FastAPI(title="SwimTab Panel", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return validation_response(exc)

    @app.exception_handler(PolicyValidationError)
    async def policy_error(request, exc):
        return policy_response(exc)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        return response_error(exc.status_code, exc.detail if isinstance(exc.detail, str) else "Ошибка запроса.",
                              headers=exc.headers)

    @app.exception_handler(sqlite3.Error)
    async def database_error(request, exc):
        busy = getattr(exc, "sqlite_errorcode", None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
        return response_error(503, "Database busy" if busy else "Database unavailable",
                              headers={"Retry-After": "2"})

    @app.middleware("http")
    async def security_headers(request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            request_origin = request.headers.get("origin")
            if request_origin is not None and request_origin != origin:
                return response_error(403, "Origin forbidden")
            if request.headers.get("sec-fetch-site") == "cross-site":
                return response_error(403, "Cross-site request forbidden")
            try:
                content_length = int(request.headers.get("content-length", "0"))
            except ValueError:
                return response_error(400, "Invalid content length")
            limit = MAX_ATHLETES_BODY_BYTES if request.url.path in {
                '/api/athletes/check', '/api/athletes/live/sync'} else MAX_BODY_BYTES
            if content_length > limit or content_length < 0:
                return response_error(413, "Request too large")
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app.add_middleware(LimitedRequestBody)

    def connection():
        with closing_db(db_path) as conn:
            yield conn

    def request_ip(request):
        # Enable only when the API is isolated and the trusted reverse proxy
        # overwrites X-Real-IP. Never consume a client-controlled XFF chain.
        if trust_proxy:
            raw = request.headers.get("X-Real-IP", "")
            try:
                return str(ipaddress.ip_address(raw))
            except ValueError:
                pass
        return request.client.host if request.client else ""

    def password_work(function, *args):
        if not password_slots.acquire(blocking=False):
            error(429, "Authentication service busy")
        try:
            return function(*args)
        finally:
            password_slots.release()

    def panel_audit(conn, request, username, operation, path="", detail="", allowed=True):
        return audit(conn, username, operation, path, allowed=allowed, detail=detail,
                     ip=request_ip(request), source="panel")

    def get_session(request: Request, conn=Depends(connection)):
        token = request.cookies.get(COOKIE, "")
        if not token or len(token) > 128:
            error(401, "Authentication required")
        row = conn.execute(
            """SELECT u.*, s.csrf_token, s.token_hash FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.expires_at>? AND u.active=1 AND u.role!='ftp'""",
            (digest(token), int(time.time())),
        ).fetchone()
        if row is None:
            error(401, "Authentication required")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            csrf = request.headers.get("X-CSRF-Token", "")
            if not csrf or not hmac.compare_digest(csrf.encode("utf-8"), row["csrf_token"].encode("utf-8")):
                error(403, "Invalid CSRF token")
        return row

    def admin(user=Depends(get_session)):
        if user["role"] != "admin":
            error(403, "Administrator required")
        return user

    def fetch_user(conn, user_id):
        row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None:
            error(404, "User not found")
        return row

    def fetch_rule(conn, rule_id):
        row = conn.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
        if row is None:
            error(404, "Rule not found")
        return row

    def validate_policy(scope, pattern, permissions, effect):
        try:
            return validate_rule(scope, pattern, permissions, effect)
        except ValueError as exc:
            raise PolicyValidationError(str(exc)) from None

    def selected_publication(publication_id):
        try:
            path = normalize_path('/' + publication_id)
            if path != '/' + publication_id or len(publication_id.split('/')) != 3:
                raise ValueError('Invalid publication')
            folder = publication_location(public_root, publication_id)
            if not (folder / 'index.html').is_file() or (folder / 'index.html').is_symlink():
                error(404, 'Протоколы соревнования не найдены.')
            with catalog_path.open('rb') as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                error(503, 'Каталог временно недоступен.')
            catalog = json.loads(raw)
            item = next((entry for entry in catalog.get('competitions', [])
                         if valid_competition(entry) and entry['id'] == publication_id), None)
            if item is None:
                error(404, 'Соревнование не найдено в каталоге.')
            return item
        except ValueError:
            error(422, 'Неверный путь соревнования.')
        except OSError:
            error(503, 'Каталог временно недоступен.')

    @app.get('/api/athletes/status')
    def athletes_status(publication_id: str = Query(max_length=512), user=Depends(admin), conn=Depends(connection)):
        publication = selected_publication(publication_id)
        page = publication_location(public_root, publication_id) / 'athletes.html'
        try:
            stored = read_publication(public_root, publication_id) or {}
        except (ValueError, OSError):
            error(503, 'Сохранённая модель временно недоступна.')
        live = conn.execute('SELECT expected_name,identity_hash,last_seen_at FROM athlete_live_tokens WHERE publication_id=?', (publication_id,)).fetchone()
        system_configured = conn.execute('SELECT 1 FROM athlete_live_system_key WHERE singleton=1').fetchone()
        shared = conn.execute('''SELECT identity_hash,expected_name,identity_dates,last_seen_at
            FROM athlete_live_system_bindings WHERE publication_id=?''', (publication_id,)).fetchone() if system_configured else None
        # A global publication is connected without creating/elevating a
        # legacy per-publication token or showing a system-key plaintext.
        # Do not advertise a stale binding after a catalog title/date edit.
        shared_dates = set(json.loads(shared['identity_dates'])) if shared else set()
        use_shared = bool(shared and shared['identity_hash']
                          and normalized_meet_name(shared['expected_name']) == normalized_meet_name(publication['title'])
                          and shared_dates.intersection(publication.get('sessionDates') or []))
        return {'published': page.is_file() and not page.is_symlink(),
                'source': stored.get('source'), 'updated_at': stored.get('updatedAt'),
                'revision': stored.get('revision'), 'live_connected': use_shared or live is not None,
                'live_expected_name': publication['title'] if use_shared else live['expected_name'] if live else None,
                'live_bound': use_shared or bool(live and live['identity_hash']),
                'live_last_seen_at': shared['last_seen_at'] if use_shared else live['last_seen_at'] if live else None,
                'url': '/' + '/'.join(quote(
                    part, safe='') for part in publication_id.split('/')) + '/athletes.html'}

    def validate_athlete_target(snapshot, publication):
        dates = {session.date.isoformat() for session in snapshot.sessions}
        known_dates = set(publication.get('sessionDates', []))
        if known_dates and dates.isdisjoint(known_dates):
            error(422, 'Даты источника не совпадают с датами выбранного соревнования.')
        if not any(date.startswith(str(publication['year']) + '-') for date in dates):
            error(422, 'Год источника не совпадает с годом выбранной публикации.')

    @app.post('/api/athletes/check')
    def athletes_check(payload: AthletesFile, user=Depends(admin)):
        publication = selected_publication(payload.publication_id)
        try:
            content = decode_request(payload.filename, payload.content_base64)
            with athlete_parse_slots:
                snapshot, summary = parse_lenex(content, payload.filename)
                validate_athlete_target(snapshot, publication)
                review_id = athlete_reviews.save(user['token_hash'], payload.publication_id, snapshot)
        except ValueError as exc:
            error(422, str(exc))
        return {'summary': summary, 'publication_name': publication['title'],
                'source_sha256': hashlib.sha256(content).hexdigest(), 'review_id': review_id}

    @app.post('/api/athletes/publish')
    def athletes_publish(payload: AthletesPublish, request: Request, user=Depends(admin), conn=Depends(connection)):
        publication = selected_publication(payload.publication_id)
        try:
            snapshot = athlete_reviews.get(payload.review_id, user['token_hash'], payload.publication_id)
            if snapshot is None:
                error(409, 'Проверка устарела. Выберите файл и проверьте его заново.')
            validate_athlete_target(snapshot, publication)
            summary = snapshot.summary()
            with write_transaction(conn):
                path, envelope, changed = publish_snapshot(public_root, payload.publication_id, snapshot, 'lenex')
                # LENEX is an equal publication source, not a credential
                # management action. Keep the existing Live Info key, bound
                # source identity and pending one-use pairing ticket intact.
                # Operators revoke/rotate keys explicitly in system settings.
                panel_audit(conn, request, user['username'], 'athletes.publish', path,
                            detail=f"{summary['athletes']} athletes, {summary['races']} starts")
        except ValueError as exc:
            error(422, str(exc))
        except OSError:
            error(503, 'Не удалось сохранить страницу спортсменов.')
        return {'published': True, 'url': path, 'summary': summary, 'revision': envelope['revision']}

    def checked_live_name(value):
        name = value.strip()
        if (len(name) > 512 or not normalized_meet_name(name)
                or any(unicodedata.category(char).startswith('C') for char in name)):
            error(422, 'Укажите точное название соревнования в Meet Manager.')
        return name

    def rotate_live_token(conn, publication_id, name):
        token = secrets.token_urlsafe(32)
        conn.execute('''INSERT INTO athlete_live_tokens(publication_id,token_hash,expected_name,identity_hash,created_at)
            VALUES(?,?,?,NULL,?) ON CONFLICT(publication_id) DO UPDATE SET token_hash=excluded.token_hash,
            expected_name=excluded.expected_name,identity_hash=NULL,identity_number='',
            identity_dates='[]',created_at=excluded.created_at,last_seen_at=NULL''',
                     (publication_id, digest(token), name, utc_now()))
        conn.execute('DELETE FROM athlete_live_connect_tickets WHERE publication_id=?', (publication_id,))
        return token

    @app.post('/api/athletes/live/token')
    def issue_live_token(payload: LiveToken, request: Request, user=Depends(admin), conn=Depends(connection)):
        selected_publication(payload.publication_id)
        name = checked_live_name(payload.expected_name)
        with write_transaction(conn):
            token = rotate_live_token(conn, payload.publication_id, name)
            panel_audit(conn, request, user['username'], 'athletes.live.pair', '/' + payload.publication_id)
        return {'token': token, 'publication_id': payload.publication_id, 'expected_name': name}

    @app.post('/api/athletes/live/connect')
    def create_live_connect(payload: LiveConnect, request: Request,
                            user=Depends(admin), conn=Depends(connection)):
        body_only_live_connect(request)
        publication = selected_publication(payload.publication_id)
        ticket = secrets.token_urlsafe(32)
        with write_transaction(conn):
            now = int(time.time())
            session = conn.execute('''SELECT 1 FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token_hash=? AND s.expires_at>? AND u.active=1 AND u.role='admin' ''',
                                   (user['token_hash'], now)).fetchone()
            if session is None:
                error(401, 'Authentication required')
            live = conn.execute('SELECT expected_name FROM athlete_live_tokens WHERE publication_id=?',
                                (payload.publication_id,)).fetchone()
            name = checked_live_name(payload.expected_name if payload.expected_name is not None else
                                     live['expected_name'] if live else publication['title'])
            conn.execute('DELETE FROM athlete_live_connect_tickets WHERE expires_at<=?', (now,))
            conn.execute('''INSERT INTO athlete_live_connect_tickets
                (publication_id,ticket_hash,session_hash,expected_name,expires_at,
                 previewed_at,previewed_token_hash,previewed_live_name)
                VALUES(?,?,?,?,?,NULL,NULL,NULL)
                ON CONFLICT(publication_id) DO UPDATE SET ticket_hash=excluded.ticket_hash,
                session_hash=excluded.session_hash,expected_name=excluded.expected_name,
                expires_at=excluded.expires_at,previewed_at=NULL,
                previewed_token_hash=NULL,previewed_live_name=NULL''',
                         (payload.publication_id, digest(ticket), user['token_hash'], name, now + LIVE_CONNECT_SECONDS))
        return {'ticket': ticket, 'publication_id': payload.publication_id, 'expected_name': name,
                'live_connected': live is not None}

    def valid_live_connect(conn, ticket):
        now = int(time.time())
        row = conn.execute('''SELECT t.publication_id,t.expected_name,t.previewed_at,
            t.previewed_token_hash,t.previewed_live_name,u.username,
            l.token_hash AS current_hash,l.expected_name AS current_name
            FROM athlete_live_connect_tickets t JOIN sessions s ON s.token_hash=t.session_hash
            JOIN users u ON u.id=s.user_id
            LEFT JOIN athlete_live_tokens l ON l.publication_id=t.publication_id
            WHERE t.ticket_hash=? AND t.expires_at>? AND s.expires_at>? AND u.active=1 AND u.role='admin' ''',
                           (digest(ticket), now, now)).fetchone()
        if row is None:
            error(410, 'Ссылка для подключения устарела. Откройте Sync заново из панели SwimTab.')
        return row

    def reusable_live_token(row, current_token):
        return bool(current_token and row['current_hash']
                    and normalized_meet_name(row['current_name']) == normalized_meet_name(row['expected_name'])
                    and hmac.compare_digest(digest(current_token), row['current_hash']))

    def body_only_live_connect(request):
        # A browser history, referrer or access log must not receive the ticket
        # or a live token via a URL. Native Sync must send credentials in POST JSON.
        if request.scope.get('query_string'):
            error(400, 'Передавайте данные подключения только в теле POST-запроса.')

    @app.post('/api/athletes/live/connect/preview')
    def preview_live_connect(payload: LiveConnectTicket, request: Request, conn=Depends(connection)):
        body_only_live_connect(request)
        with write_transaction(conn):
            row = valid_live_connect(conn, payload.ticket)
            selected_publication(row['publication_id'])
            conn.execute('''UPDATE athlete_live_connect_tickets
                SET previewed_at=?,previewed_token_hash=?,previewed_live_name=?
                WHERE ticket_hash=?''', (int(time.time()), row['current_hash'],
                                          row['current_name'], digest(payload.ticket)))
        return {'publication_id': row['publication_id'], 'expected_name': row['expected_name'],
                'live_connected': bool(row['current_hash']),
                'reusable': reusable_live_token(row, payload.current_token)}

    @app.post('/api/athletes/live/connect/claim')
    def claim_live_connect(payload: LiveClaimTicket, request: Request, conn=Depends(connection)):
        body_only_live_connect(request)
        # All checks and redemption are serialized with rotation, revoke and
        # LENEX publication. A stale reusable preview must not rotate a token.
        with write_transaction(conn):
            row = valid_live_connect(conn, payload.ticket)
            if row['previewed_at'] is None:
                error(409, 'Сначала проверьте соревнование и подключение в SwimTab Sync.')
            selected_publication(row['publication_id'])
            row = valid_live_connect(conn, payload.ticket)
            # Compare-and-swap against the state the user just reviewed.
            # A revoke, another pairing or new token between preview and claim
            # must force a fresh preview even when confirm_replace=true.
            if (row['previewed_token_hash'] != row['current_hash']
                    or row['previewed_live_name'] != row['current_name']):
                error(409, 'Подключение изменилось после проверки. Проверьте соревнование и ключ заново.')
            if reusable_live_token(row, payload.current_token):
                # The agent already owns this token. Never expose a stored hash
                # as a credential, and do not clear bound identity/last contact.
                token = payload.current_token
                conn.execute('DELETE FROM athlete_live_connect_tickets WHERE ticket_hash=?',
                             (digest(payload.ticket),))
                reused = True
            else:
                if row['current_hash'] and not payload.confirm_replace:
                    error(409, 'Ключ уже подключён. Подтвердите его замену в SwimTab Sync.')
                token = rotate_live_token(conn, row['publication_id'], row['expected_name'])
                reused = False
            panel_audit(conn, request, row['username'],
                        'athletes.live.reuse' if reused else 'athletes.live.pair',
                        '/' + row['publication_id'])
        return {'token': token, 'publication_id': row['publication_id'],
                'expected_name': row['expected_name'], 'reused': reused}

    @app.post('/api/athletes/live/revoke')
    def revoke_live_token(payload: LiveTarget, request: Request, user=Depends(admin), conn=Depends(connection)):
        # Revocation remains possible if the publication was removed from the catalog.
        with write_transaction(conn):
            conn.execute('DELETE FROM athlete_live_tokens WHERE publication_id=?', (payload.publication_id,))
            conn.execute('DELETE FROM athlete_live_connect_tickets WHERE publication_id=?', (payload.publication_id,))
            panel_audit(conn, request, user['username'], 'athletes.live.revoke', '/' + payload.publication_id)
        return {'revoked': True}

    @app.get('/api/athletes/live/system-key')
    def get_live_system_key(request: Request, user=Depends(admin), conn=Depends(connection)):
        body_only_live_connect(request)
        # Never return the stored hash or previously issued plaintext.
        configured = conn.execute('SELECT 1 FROM athlete_live_system_key WHERE singleton=1').fetchone()
        return {'configured': configured is not None}

    @app.post('/api/athletes/live/system-key')
    def rotate_live_system_key(request: Request, user=Depends(admin), conn=Depends(connection)):
        body_only_live_connect(request)
        token = secrets.token_urlsafe(32)
        with write_transaction(conn):
            conn.execute('''INSERT INTO athlete_live_system_key(singleton,token_hash,created_at)
                VALUES(1,?,?) ON CONFLICT(singleton) DO UPDATE SET
                token_hash=excluded.token_hash,created_at=excluded.created_at''',
                         (digest(token), utc_now()))
            # Global bindings belong to publications, not to the current
            # secret. Intentional rotation leaves their identity checks intact.
            panel_audit(conn, request, user['username'], 'athletes.live.system-key.rotate')
        return {'token': token, 'configured': True}

    @app.delete('/api/athletes/live/system-key')
    def revoke_live_system_key(request: Request, user=Depends(admin), conn=Depends(connection)):
        body_only_live_connect(request)
        with write_transaction(conn):
            conn.execute('DELETE FROM athlete_live_system_key WHERE singleton=1')
            panel_audit(conn, request, user['username'], 'athletes.live.system-key.revoke')
        return {'configured': False}

    def live_auth_digest(request):
        auth = request.headers.get('Authorization', '')
        if not re.fullmatch(r'Bearer [A-Za-z0-9_-]{43}', auth):
            error(401, 'Требуется ключ Live Info.')
        return digest(auth[7:])

    def verified_global_key(conn, request):
        key_hash = live_auth_digest(request)
        configured = conn.execute('''SELECT 1 FROM athlete_live_system_key
            WHERE singleton=1 AND token_hash=?''', (key_hash,)).fetchone()
        if configured is None:
            error(401, 'Общий ключ SwimTab Sync недействителен.')
        return key_hash

    @app.post('/api/athletes/live/key/check')
    def check_live_global_key(request: Request, conn=Depends(connection)):
        body_only_live_connect(request)
        verified_global_key(conn, request)
        return {'valid': True, 'scope': 'global'}

    def verified_live_token(conn, publication_id, request):
        key_hash = live_auth_digest(request)
        configured = conn.execute('''SELECT 1 FROM athlete_live_system_key
            WHERE singleton=1 AND token_hash=?''', (key_hash,)).fetchone()
        if configured is not None:
            binding = conn.execute('''SELECT * FROM athlete_live_system_bindings
                WHERE publication_id=?''', (publication_id,)).fetchone()
            return 'global', binding
        legacy = conn.execute('''SELECT * FROM athlete_live_tokens
            WHERE publication_id=? AND token_hash=?''', (publication_id, key_hash)).fetchone()
        if legacy is None:
            error(401, 'Ключ Live Info недействителен для этой публикации.')
        return 'legacy', legacy

    def validate_global_target(snapshot, publication):
        # A system-wide token cannot choose an arbitrary source name. It is
        # restricted to an existing catalog record with a known session date.
        if normalized_meet_name(snapshot.meet.name) != normalized_meet_name(publication['title']):
            error(409, 'Название Live Info не совпадает с выбранным соревнованием каталога.')
        known_dates = set(publication.get('sessionDates') or [])
        if not known_dates:
            error(409, 'Для общего ключа у соревнования должны быть даты в каталоге.')
        validate_athlete_target(snapshot, publication)

    def validate_global_heartbeat(binding, publication):
        # Heartbeat contains no source body; check the previously verified name
        # and dates against the current catalog instead of trusting an ID alone.
        if (not binding['expected_name']
                or normalized_meet_name(binding['expected_name']) != normalized_meet_name(publication['title'])):
            error(409, 'Название соревнования изменилось в каталоге. Требуется полный снимок.')
        dates = set(json.loads(binding['identity_dates']))
        known_dates = set(publication.get('sessionDates') or [])
        if (not known_dates or not dates or dates.isdisjoint(known_dates)
                or not any(value.startswith(str(publication['year']) + '-') for value in dates)):
            error(409, 'Даты соревнования изменились в каталоге. Требуется полный снимок.')

    @app.post('/api/athletes/live/heartbeat')
    def live_heartbeat(payload: LiveTarget, request: Request, conn=Depends(connection)):
        body_only_live_connect(request)
        with write_transaction(conn):
            scope, token = verified_live_token(conn, payload.publication_id, request)
            publication = selected_publication(payload.publication_id)
            if token is None or not token['identity_hash']:
                error(409, 'Сначала необходимо отправить полный снимок соревнования.')
            if scope == 'global':
                validate_global_heartbeat(token, publication)
            try:
                stored = read_publication(public_root, payload.publication_id) or {}
                page = publication_location(public_root, payload.publication_id) / 'athletes.html'
                published = stored.get('source') == 'live-info' and page.is_file() and not page.is_symlink()
            except (ValueError, OSError):
                error(503, 'Сохранённая модель временно недоступна.')
            if scope == 'global':
                conn.execute('UPDATE athlete_live_system_bindings SET last_seen_at=? WHERE publication_id=?',
                             (utc_now(), payload.publication_id))
            else:
                conn.execute('UPDATE athlete_live_tokens SET last_seen_at=? WHERE publication_id=?',
                             (utc_now(), payload.publication_id))
        return {'published': published, 'revision': stored.get('revision') if published else '', 'changed': False}

    @app.post('/api/athletes/live/sync')
    def sync_live(payload: LiveSync, request: Request, conn=Depends(connection)):
        body_only_live_connect(request)
        scope, token = verified_live_token(conn, payload.publication_id, request)
        publication = selected_publication(payload.publication_id)
        try:
            identity = live_identity(payload.resources)
            meet_number = live_meet_number(payload.resources)
            expected_name = publication['title'] if scope == 'global' else token['expected_name']
            if normalized_meet_name(payload.resources['/globals']['name']) != normalized_meet_name(expected_name):
                error(409, 'Открыто другое соревнование. Отправка остановлена.')
            with athlete_parse_slots:
                snapshot = normalize_live_info(payload.resources)
                standings, records = optional_tables(payload.resources)
                snapshot = snapshot.model_copy(update={'standings': standings, 'records': records})
            if scope == 'global':
                validate_global_target(snapshot, publication)
            else:
                validate_athlete_target(snapshot, publication)
            current_dates = {session.date.isoformat() for session in snapshot.sessions}
            with write_transaction(conn):
                scope_now, token = verified_live_token(conn, payload.publication_id, request)
                if scope_now != scope:
                    error(401, 'Ключ Live Info был изменён. Повторите подключение.')
                publication_now = selected_publication(payload.publication_id)
                expected_name = publication_now['title'] if scope == 'global' else token['expected_name']
                if (normalized_meet_name(snapshot.meet.name) != normalized_meet_name(expected_name)
                        or live_identity(payload.resources) != identity
                        or normalized_meet_name(snapshot.meet.city) != normalized_meet_name(payload.resources['/globals'].get('city'))):
                    error(409, 'Открыто другое соревнование. Отправка остановлена.')
                if scope == 'global':
                    validate_global_target(snapshot, publication_now)
                else:
                    validate_athlete_target(snapshot, publication_now)
                if token is not None:
                    verified_live_identity(token, payload.resources, identity, meet_number, current_dates,
                                           public_root, payload.publication_id)
                path, envelope, changed = publish_snapshot(public_root, payload.publication_id, snapshot, 'live-info')
                if scope == 'global':
                    conn.execute('''INSERT INTO athlete_live_system_bindings
                        (publication_id,identity_hash,expected_name,identity_number,identity_dates,created_at,last_seen_at)
                        VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(publication_id) DO UPDATE SET
                        identity_hash=excluded.identity_hash,
                        expected_name=excluded.expected_name,
                        identity_number=CASE WHEN excluded.identity_number=''
                            THEN athlete_live_system_bindings.identity_number ELSE excluded.identity_number END,
                        identity_dates=excluded.identity_dates,last_seen_at=excluded.last_seen_at''',
                                 (payload.publication_id, identity, snapshot.meet.name, meet_number,
                                  json.dumps(sorted(current_dates)), utc_now(), utc_now()))
                else:
                    conn.execute('''UPDATE athlete_live_tokens SET identity_hash=?,
                        identity_number=CASE WHEN ?='' THEN identity_number ELSE ? END,
                        identity_dates=?,last_seen_at=? WHERE publication_id=?''',
                                 (identity, meet_number, meet_number,
                                  json.dumps(sorted(current_dates)), utc_now(), payload.publication_id))
                if changed:
                    panel_audit(conn, request, 'live-info', 'athletes.live.sync', path,
                                detail=envelope['revision'])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            error(422, 'Некорректные данные Live Info. Проверьте источник.')
        except OSError:
            error(503, 'Не удалось сохранить данные соревнования.')
        return {'published': True, 'url': path, 'revision': envelope['revision'], 'changed': changed,
                'summary': snapshot.summary()}

    @app.get("/api/health")
    def health(conn=Depends(connection)):
        conn.execute("SELECT id FROM users LIMIT 1").fetchone()
        return {"status": "ok"}

    @app.post("/api/auth/login")
    def login(payload: Login, request: Request, response: Response, conn=Depends(connection)):
        username = payload.username.strip()
        now = int(time.time())
        buckets = [("ip:" + digest(request_ip(request)), 60), ("account:" + digest(username.casefold()), 8)]
        with write_transaction(conn):
            conn.execute("DELETE FROM login_attempts WHERE attempted_at<=?", (now - LOGIN_WINDOW,))
            if any(conn.execute("SELECT count(*) FROM login_attempts WHERE bucket=?", (b,)).fetchone()[0] >= cap
                   for b, cap in buckets):
                error(429, "Too many login attempts")
            conn.executemany("INSERT INTO login_attempts(bucket,attempted_at) VALUES(?,?)",
                             [(b, now) for b, _ in buckets])
        user = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        eligible = user is not None and user["active"] and user["role"] != "ftp"
        valid = password_work(verify_password, user["password_hash"] if eligible else app.state.dummy_hash, payload.password)
        if not (eligible and valid):
            panel_audit(conn, request, username, "login", allowed=False, detail="Invalid credentials")
            error(401, "Invalid credentials")
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with write_transaction(conn):
            # A concurrent password reset/deactivation must not mint a stale session.
            current = fetch_user(conn, user["id"])
            if not current["active"] or current["role"] == "ftp" or current["password_hash"] != user["password_hash"]:
                error(401, "Invalid credentials")
            conn.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
            old_token = request.cookies.get(COOKIE, "")
            if old_token and len(old_token) <= 128:
                conn.execute("DELETE FROM sessions WHERE token_hash=?", (digest(old_token),))
            conn.execute("INSERT INTO sessions VALUES(?,?,?,?)", (digest(token), user["id"], csrf, now + SESSION_SECONDS))
            conn.execute("DELETE FROM login_attempts WHERE bucket=?", (buckets[1][0],))
            panel_audit(conn, request, user["username"], "login")
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, secure=secure_cookie,
                            httponly=True, samesite="strict", path="/")
        return {"user": public_user(current, app.state.root_id), "csrf_token": csrf}

    @app.get("/api/auth/me")
    def me(user=Depends(get_session)):
        return {"user": public_user(user, app.state.root_id), "csrf_token": user["csrf_token"]}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, user=Depends(get_session), conn=Depends(connection)):
        with write_transaction(conn):
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (user["token_hash"],))
            panel_audit(conn, request, user["username"], "logout")
        response.delete_cookie(COOKIE, path="/", secure=secure_cookie, httponly=True, samesite="strict")
        return {"ok": True}

    @app.get("/api/users")
    def users(user=Depends(get_session), conn=Depends(connection)):
        return [public_user(row, app.state.root_id) for row in conn.execute("SELECT * FROM users ORDER BY username")]

    @app.post("/api/users", status_code=201)
    def create_user(payload: UserCreate, request: Request, actor=Depends(admin), conn=Depends(connection)):
        if payload.username.casefold() in {app.state.root_username.casefold(), "anonymous"}:
            error(409, "Username reserved for the primary administrator")
        if payload.role != "ftp":
            return response_error(409, "Можно создавать только FTP-пользователей.",
                                  [{"field": "role", "code": "invalid_value"}])
        password = payload.password or secrets.token_urlsafe(24)
        encoded = password_work(PASSWORD_HASHER.hash, password)
        try:
            with write_transaction(conn):
                user_id = allocate_id(conn, "users")
                conn.execute(
                    "INSERT INTO users(id,username,display_name,password_hash,role,active,created_at) VALUES(?,?,?,?,?,?,?)",
                    (user_id, payload.username, payload.display_name, encoded, payload.role, int(payload.active), utc_now()),
                )
                row = fetch_user(conn, user_id)
                panel_audit(conn, request, actor["username"], "user.create", detail=f"User {row['username']} created")
        except sqlite3.IntegrityError:
            error(409, "Username already exists")
        result = public_user(row, app.state.root_id)
        if payload.password is None:
            result["password"] = password
        return result

    @app.patch("/api/users/{user_id}")
    def patch_user(payload: UserPatch, request: Request, user_id: int = PathParam(gt=0, le=MAX_ID),
                   actor=Depends(admin), conn=Depends(connection)):
        if user_id == app.state.root_id:
            error(409, "Primary administrator is managed through FTP_USER and FTP_PASSWORD")
        changes = payload.model_dump(exclude_none=True)
        if not changes:
            error(422, "No changes")
        with write_transaction(conn):
            old = fetch_user(conn, user_id)
            active = changes.get("active", old["active"])
            role = changes.get("role", old["role"])
            if "role" in changes and role != "ftp" and role != old["role"]:
                return response_error(409, "Можно назначать только роль FTP-пользователя.",
                                      [{"field": "role", "code": "invalid_value"}])
            if old["role"] == "admin" and old["active"] and (not active or role != "admin"):
                count = conn.execute("SELECT count(*) FROM users WHERE role='admin' AND active=1").fetchone()[0]
                if count <= 1:
                    error(409, "At least one active administrator must remain")
            conn.execute("UPDATE users SET display_name=?, role=?, active=? WHERE id=?",
                         (changes.get("display_name", old["display_name"]), role, int(active), user_id))
            if role != old["role"] or bool(active) != bool(old["active"]):
                conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            panel_audit(conn, request, actor["username"], "user.update", detail=f"User {old['username']} updated")
            row = fetch_user(conn, user_id)
        return public_user(row, app.state.root_id)

    @app.post("/api/users/{user_id}/reset-password")
    def reset_password(request: Request, user_id: int = PathParam(gt=0, le=MAX_ID), payload: PasswordReset | None = None,
                       actor=Depends(admin), conn=Depends(connection)):
        if user_id == app.state.root_id:
            error(409, "Primary administrator password is managed through FTP_PASSWORD")
        supplied = payload.password if payload else None
        password = supplied or secrets.token_urlsafe(24)
        encoded = password_work(PASSWORD_HASHER.hash, password)
        with write_transaction(conn):
            row = fetch_user(conn, user_id)
            conn.execute("UPDATE users SET password_hash=? WHERE id=?", (encoded, user_id))
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            panel_audit(conn, request, actor["username"], "user.password_reset", detail=f"Password reset for {row['username']}")
        return {"ok": True, **({"password": password} if supplied is None else {})}

    @app.delete("/api/users/{user_id}")
    def delete_user(request: Request, user_id: int = PathParam(gt=0, le=MAX_ID),
                    actor=Depends(admin), conn=Depends(connection)):
        if user_id == app.state.root_id:
            error(409, "Primary administrator is managed through FTP_USER and FTP_PASSWORD")
        if user_id == actor["id"]:
            error(409, "Cannot delete own account")
        with write_transaction(conn):
            old = fetch_user(conn, user_id)
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            panel_audit(conn, request, actor["username"], "user.delete", detail=f"User {old['username']} deleted")
        return {"ok": True}

    @app.get("/api/rules")
    def rules(user=Depends(get_session), conn=Depends(connection)):
        return [public_rule(row) for row in conn.execute("SELECT * FROM rules ORDER BY id")]

    @app.post("/api/rules", status_code=201)
    def create_rule(payload: RuleCreate, request: Request, actor=Depends(admin), conn=Depends(connection)):
        if payload.user_id == app.state.root_id:
            error(409, "Primary administrator has unrestricted FTP access")
        permissions = payload.permissions.model_dump()
        scope = validate_policy(payload.scope_prefix, payload.pattern, permissions, payload.effect)
        with write_transaction(conn):
            account = fetch_user(conn, payload.user_id)
            if account["role"] != "ftp":
                error(409, "Only FTP users may have FTP rules")
            rule_id = allocate_id(conn, "rules")
            conn.execute(
                "INSERT INTO rules(id,user_id,scope_prefix,pattern,effect,permissions,created_at) VALUES(?,?,?,?,?,?,?)",
                (rule_id, payload.user_id, scope, payload.pattern, payload.effect, json.dumps(permissions), utc_now()),
            )
            panel_audit(conn, request, actor["username"], "rule.create", scope, f"Rule {rule_id} for {account['username']}")
            row = fetch_rule(conn, rule_id)
        return public_rule(row)

    @app.patch("/api/rules/{rule_id}")
    def patch_rule(payload: RulePatch, request: Request, rule_id: int = PathParam(gt=0, le=MAX_ID),
                   actor=Depends(admin), conn=Depends(connection)):
        changes = payload.model_dump(exclude_none=True)
        if not changes:
            error(422, "No changes")
        with write_transaction(conn):
            old = public_rule(fetch_rule(conn, rule_id))
            if old["user_id"] == app.state.root_id:
                error(409, "Primary administrator has unrestricted FTP access")
            if fetch_user(conn, old["user_id"])["role"] != "ftp":
                error(409, "Only FTP users may have FTP rules")
            merged = {**old, **changes}
            scope = validate_policy(merged["scope_prefix"], merged["pattern"], merged["permissions"], merged["effect"])
            conn.execute("UPDATE rules SET scope_prefix=?, pattern=?, permissions=?, effect=? WHERE id=?",
                         (scope, merged["pattern"], json.dumps(merged["permissions"]), merged["effect"], rule_id))
            panel_audit(conn, request, actor["username"], "rule.update", scope, f"Rule {rule_id} updated")
            row = fetch_rule(conn, rule_id)
        return public_rule(row)

    @app.delete("/api/rules/{rule_id}")
    def delete_rule(request: Request, rule_id: int = PathParam(gt=0, le=MAX_ID), actor=Depends(admin), conn=Depends(connection)):
        with write_transaction(conn):
            old = fetch_rule(conn, rule_id)
            if old["user_id"] == app.state.root_id:
                error(409, "Primary administrator has unrestricted FTP access")
            conn.execute("DELETE FROM rules WHERE id=?", (rule_id,))
            panel_audit(conn, request, actor["username"], "rule.delete", old["scope_prefix"], f"Rule {rule_id} deleted")
        return {"ok": True}

    @app.get("/api/audit")
    def list_audit(limit: int = Query(100, ge=1, le=1000), before_id: int | None = Query(None, gt=0, le=MAX_ID),
                   include_tests: bool = False, include_technical: bool = False,
                   user=Depends(get_session), conn=Depends(connection)):
        if (include_tests or include_technical) and user["role"] != "admin":
            error(403, "Administrator required")
        rows = conn.execute(
            f"""SELECT * FROM audit WHERE (? IS NULL OR id<?)
               AND (? OR NOT (source='ftp' AND allowed=1 AND operation IN ('list','cwd','read','rename_from')))
               AND (? OR NOT {AUDIT_SMOKE}) ORDER BY id DESC LIMIT ?""",
            (before_id, before_id, int(include_technical), int(include_tests), limit),
        )
        return [{**dict(row), "allowed": bool(row["allowed"])} for row in rows]

    @app.get("/api/publications")
    def publications(user=Depends(get_session), conn=Depends(connection)):
        try:
            with catalog_path.open("rb") as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError("Catalog too large")
            data = json.loads(raw)
            if (not isinstance(data, dict) or data.get("schemaVersion") != 1
                    or not isinstance(data.get("generatedAt"), str)
                    or not isinstance(data.get("competitions"), list)
                    or not all(valid_competition(entry) for entry in data["competitions"])):
                raise ValueError("Invalid catalog")
            data["generatedAt"].encode("utf-8")
        except (OSError, ValueError):
            error(503, "Catalog unavailable")
        attach_last_publishers(conn, data["competitions"])
        return data

    @app.get("/api/files")
    def files(path: str = Query("/", max_length=2048), user=Depends(get_session)):
        try:
            path = normalize_path(path)
        except ValueError:
            error(422, "Invalid path")
        try:
            root = public_root.resolve()
            folder = root
            for part in path.strip("/").split("/") if path != "/" else []:
                folder = folder / part
                if folder.is_symlink() or (hasattr(folder, "is_junction") and folder.is_junction()):
                    error(404, "Directory not found")
            folder.resolve().relative_to(root)
            if not folder.is_dir():
                error(404, "Directory not found")
            entries = []
            for item in folder.iterdir():
                if item.name.startswith(".") or item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                    continue
                try:
                    item_path = normalize_path(path.rstrip("/") + "/" + item.name)
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        kind = "directory"
                    elif stat.S_ISREG(info.st_mode):
                        kind = "file"
                    else:
                        continue
                except (OSError, ValueError):
                    continue
                entries.append({"name": item.name, "path": item_path, "type": kind,
                                "size": info.st_size if kind == "file" else None,
                                "modified_at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()})
                if len(entries) > 10000:
                    error(413, "Directory too large")
        except (OSError, ValueError):
            error(404, "Directory not found")
        return {"path": path, "files": sorted(entries, key=lambda x: (x["type"] != "directory", x["name"].casefold()))}

    @app.post("/api/access/check")
    def access_check(payload: AccessCheck, user=Depends(get_session), conn=Depends(connection)):
        try:
            path = normalize_path(payload.path)
            if payload.target_path is not None:
                target = normalize_path(payload.target_path)
            else:
                target = None
        except ValueError:
            error(422, "Invalid path")
        if payload.username == app.state.root_username:
            return {"allowed": path != "/" and (payload.operation != "rename" or target not in {None, "/"})}
        allowed = check_access(conn, payload.username, payload.operation, payload.path, payload.target_path)
        return {"allowed": allowed}

    return app


app = create_app()

