"""SQLite-backed authorization shared by the panel and FTP service.

Patterns are a deliberately restricted subset of anchored regular expressions:
^/.*$ or ^/<year>/<series>/<competition>/.*$. The year may be [0-9]{4},
series/code may be [^/]+, and literal segments can be regex-escaped.
No general-purpose regex supplied by users is executed.
"""
import json
import re
import sqlite3
from datetime import datetime, timezone

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error

OPERATIONS = frozenset({"create", "replace", "mkdir", "delete", "rename"})
PASSWORD_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
_WILDCARD = "[^/]+"
_YEAR = "[0-9]{4}"
_YEAR_TOKEN = object()
_ANY_TOKEN = object()
_REGEX_META = frozenset(".*+?^$(){}[]|\\")


def _literal_segment(expression):
    """Decode JS-escaped literal segments without interpreting arbitrary regex."""
    chars = []
    i = 0
    while i < len(expression):
        ch = expression[i]
        if ch == "\\":
            i += 1
            if i == len(expression) or expression[i] not in _REGEX_META | {"-"}:
                raise ValueError("Unsupported literal segment")
            chars.append(expression[i])
        elif ch in _REGEX_META:
            raise ValueError("Regex metacharacters must be escaped in literal segments")
        else:
            chars.append(ch)
        i += 1
    value = "".join(chars)
    if not value or "/" in value:
        raise ValueError("Invalid literal segment")
    normalize_path("/" + value)
    return value


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    # FastAPI may run a synchronous dependency and its endpoint on different
    # worker threads. A connection is still scoped to exactly one request.
    conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


def verify_password(encoded, password):
    if not isinstance(encoded, str) or not encoded.startswith("$argon2id$"):
        return False
    try:
        return PASSWORD_HASHER.verify(encoded, password)
    except (Argon2Error, ValueError, TypeError):
        return False


def normalize_path(path):
    if not isinstance(path, str) or len(path) > 2048:
        raise ValueError("Invalid path")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Invalid path") from None
    if "\\" in path or ":" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise ValueError("Invalid path")
    parts = path.strip("/").split("/")
    if parts == [""]:
        return "/"
    if any(not p or p in {".", ".."} or p.startswith(".") or len(p) > 255 for p in parts):
        raise ValueError("Invalid path")
    return "/" + "/".join(parts)


def parse_pattern(pattern):
    """Return three segment matchers, or None for all public paths."""
    if pattern == "^/.*$":
        return None
    if not isinstance(pattern, str) or len(pattern) > 512 or not pattern.startswith("^/") or not pattern.endswith("/.*$"):
        raise ValueError("Unsupported access pattern")
    # Consume three segments. The slash inside the fixed wildcard is not a separator.
    tail = pattern[2:-4]
    tokens = []
    for index in range(3):
        if tail.startswith(_WILDCARD):
            token = _WILDCARD
            rest = tail[len(token):]
        else:
            token, _, remainder = tail.partition("/")
            rest = tail[len(token):]
        if index < 2:
            if not rest.startswith("/"):
                raise ValueError("Expected three path segments")
            tail = rest[1:]
        elif rest:
            raise ValueError("Unexpected extra segment")
        if index == 0:
            if token in {_YEAR, r"\d{4}"}:
                token = _YEAR_TOKEN
            elif not re.fullmatch(r"[0-9]{4}", token):
                raise ValueError("Invalid year pattern")
        elif token == _WILDCARD:
            token = _ANY_TOKEN
        else:
            token = _literal_segment(token)
        tokens.append(token)
    return tuple(tokens)


def _matches_segment(token, value):
    if token is _YEAR_TOKEN:
        return bool(re.fullmatch(r"[0-9]{4}", value))
    if token is _ANY_TOKEN:
        return bool(value)
    return token == value


def validate_rule(scope_prefix, pattern, permissions, effect):
    scope = normalize_path(scope_prefix)
    tokens = parse_pattern(pattern)
    if effect not in {"allow", "deny"}:
        raise ValueError("Invalid effect")
    if not isinstance(permissions, dict) or set(permissions) != OPERATIONS or any(type(v) is not bool for v in permissions.values()):
        raise ValueError("Expected all five boolean permissions")
    if tokens is not None:
        segments = scope.strip("/").split("/") if scope != "/" else []
        if len(segments) > 3 or any(not _matches_segment(t, s) for t, s in zip(tokens, segments)):
            raise ValueError("Scope does not match pattern")
        if any(t in {_YEAR_TOKEN, _ANY_TOKEN} for t in tokens[:len(segments)]):
            raise ValueError("Scope must stop before a wildcard")
    return scope


def _under(path, scope):
    return scope == "/" or path == scope or path.startswith(scope + "/")


def _pattern_matches(pattern, path, operation, effect="allow"):
    tokens = parse_pattern(pattern)
    if tokens is None:
        return path != "/"
    parts = path.strip("/").split("/")
    if len(parts) < 4 and operation not in {"mkdir", "delete"}:
        return False
    if len(parts) < 3 and operation != "mkdir":
        return False
    # A specific deny must not prevent creating a shared ancestor needed by
    # an unrelated allowed publication. Deny only if all descendants match.
    if effect == "deny" and len(parts) < 3 and any(
        t not in {_YEAR_TOKEN, _ANY_TOKEN} for t in tokens[len(parts):]
    ):
        return False
    if not all(_matches_segment(t, p) for t, p in zip(tokens, parts)):
        return False
    # Directory creation and removal may include the competition directory.
    # File creation/replacement and rename are limited to its descendants.
    return path != "/"


def _one_path(rules, operation, path):
    if path == "/":
        return False
    permitted = False
    for rule in rules:
        try:
            permissions = json.loads(rule["permissions"])
            if permissions.get(operation) is not True:
                continue
            scope = normalize_path(rule["scope_prefix"])
            if not _under(path, scope) and not (rule["effect"] == "allow" and operation == "mkdir" and _under(scope, path)):
                continue
            if not _pattern_matches(rule["pattern"], path, operation, rule["effect"]):
                continue
            if rule["effect"] == "deny":
                return False
            if rule["effect"] == "allow":
                permitted = True
        except (ValueError, TypeError, KeyError, AttributeError):
            # Invalid database rules cannot grant access.
            return False
    return permitted


def check_access(conn, username, operation, path, target_path=None):
    if operation not in OPERATIONS:
        return False
    try:
        path = normalize_path(path)
        if operation == "rename":
            if target_path is None:
                return False
            target_path = normalize_path(target_path)
    except ValueError:
        return False
    user = conn.execute("SELECT id FROM users WHERE username=? AND active=1 AND role='ftp'", (username,)).fetchone()
    if user is None:
        return False
    rules = conn.execute("SELECT * FROM rules WHERE user_id=?", (user["id"],)).fetchall()
    # Rename may cross competitions, but both paths independently need
    # permission. A deny on either side overrides any wildcard allow.
    return _one_path(rules, operation, path) and (
        operation != "rename" or _one_path(rules, operation, target_path)
    )


def audit(conn, username, operation, path="", target_path=None, allowed=True, detail="", ip="", source="ftp"):
    user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
    result = conn.execute(
        """INSERT INTO audit(created_at,username,user_id,operation,path,target_path,allowed,detail,ip,source)
           VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (utc_now(), str(username)[:128], user["id"] if user else None,
         str(operation)[:80], str(path)[:2048], str(target_path)[:2048] if target_path is not None else None,
         int(bool(allowed)), str(detail)[:1024], str(ip)[:128], str(source)[:32]),
    )
    return result.lastrowid

