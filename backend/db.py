import os
from contextlib import contextmanager
from pathlib import Path

from shared.acl import PASSWORD_HASHER, audit, connect, utc_now, verify_password

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('admin','operator','viewer','ftp')),
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope_prefix TEXT NOT NULL,
    pattern TEXT NOT NULL,
    effect TEXT NOT NULL CHECK(effect IN ('allow','deny')),
    permissions TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rules_user_idx ON rules(user_id);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    username TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    operation TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    target_path TEXT,
    allowed INTEGER NOT NULL CHECK(allowed IN (0,1)),
    detail TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'ftp'
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user_idx ON sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_expiry_idx ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS login_attempts (
    bucket TEXT NOT NULL,
    attempted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS login_attempts_idx ON login_attempts(bucket,attempted_at);
CREATE INDEX IF NOT EXISTS login_attempts_time_idx ON login_attempts(attempted_at);
CREATE TABLE IF NOT EXISTS root_account (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE RESTRICT
);
CREATE TABLE IF NOT EXISTS id_sequences (
    entity TEXT PRIMARY KEY CHECK(entity IN ('users','rules')),
    last_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS athlete_live_tokens (
    publication_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    expected_name TEXT NOT NULL,
    identity_hash TEXT,
    identity_number TEXT NOT NULL DEFAULT '',
    identity_dates TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    last_seen_at TEXT
);
-- The manually managed system credential is separate from all legacy,
-- per-publication Live Info tokens. The plaintext is never stored.
CREATE TABLE IF NOT EXISTS athlete_live_system_key (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    token_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);
-- Stable identity is pinned independently for each catalog publication.
-- Replacing the system key never silently changes existing meet bindings.
CREATE TABLE IF NOT EXISTS athlete_live_system_bindings (
    publication_id TEXT PRIMARY KEY,
    identity_hash TEXT NOT NULL,
    expected_name TEXT NOT NULL DEFAULT '',
    identity_number TEXT NOT NULL DEFAULT '',
    identity_dates TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    last_seen_at TEXT
);
CREATE TABLE IF NOT EXISTS athlete_live_connect_tickets (
    publication_id TEXT PRIMARY KEY,
    ticket_hash TEXT NOT NULL UNIQUE,
    session_hash TEXT NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
    expected_name TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    previewed_at INTEGER,
    previewed_token_hash TEXT,
    previewed_live_name TEXT
);
CREATE INDEX IF NOT EXISTS athlete_live_connect_expiry_idx ON athlete_live_connect_tickets(expires_at);
CREATE INDEX IF NOT EXISTS athlete_live_connect_session_idx ON athlete_live_connect_tickets(session_hash);
"""

def database_path():
    return os.getenv("PANEL_DATABASE", "/state/panel.sqlite3")


def init_db(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing_db(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, 1):
            raise RuntimeError("Unsupported database schema version")
        conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nPRAGMA user_version=1;\nCOMMIT;")
        with write_transaction(conn):
            if 'last_seen_at' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_tokens)')}:
                conn.execute('ALTER TABLE athlete_live_tokens ADD COLUMN last_seen_at TEXT')
            # Legacy tokens retain their original identity_hash. We migrate it
            # only after the next verified full snapshot, never on DB startup.
            if 'identity_number' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_tokens)')}:
                conn.execute("ALTER TABLE athlete_live_tokens ADD COLUMN identity_number TEXT NOT NULL DEFAULT ''")
            if 'identity_dates' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_tokens)')}:
                conn.execute("ALTER TABLE athlete_live_tokens ADD COLUMN identity_dates TEXT NOT NULL DEFAULT '[]'")
            if 'expected_name' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_system_bindings)')}:
                # Only older experimental shared-binding databases lack the
                # title; empty is intentionally untrusted until a full sync.
                conn.execute("ALTER TABLE athlete_live_system_bindings ADD COLUMN expected_name TEXT NOT NULL DEFAULT ''")
            # Existing local installations may already have the first ticket
            # table. An unpreviewed ticket must never become claimable during
            # the upgrade; previewed_at is deliberately NULL by default.
            if 'previewed_at' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_connect_tickets)')}:
                conn.execute('ALTER TABLE athlete_live_connect_tickets ADD COLUMN previewed_at INTEGER')
            if 'previewed_token_hash' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_connect_tickets)')}:
                conn.execute('ALTER TABLE athlete_live_connect_tickets ADD COLUMN previewed_token_hash TEXT')
            if 'previewed_live_name' not in {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_connect_tickets)')}:
                conn.execute('ALTER TABLE athlete_live_connect_tickets ADD COLUMN previewed_live_name TEXT')
            for entity in ("users", "rules"):
                largest = conn.execute(f"SELECT coalesce(max(id),0) FROM {entity}").fetchone()[0]
                conn.execute("""INSERT INTO id_sequences(entity,last_id) VALUES(?,?)
                    ON CONFLICT(entity) DO UPDATE SET last_id=max(last_id,excluded.last_id)""",
                             (entity, largest))


def allocate_id(conn, entity):
    """Avoid reusing deleted account/rule IDs in stale UI requests."""
    if entity not in {"users", "rules"}:
        raise ValueError("Invalid entity")
    largest = conn.execute(f"SELECT coalesce(max(id),0) FROM {entity}").fetchone()[0]
    return conn.execute(
        "UPDATE id_sequences SET last_id=max(last_id,?)+1 WHERE entity=? RETURNING last_id",
        (largest, entity),
    ).fetchone()[0]


def sync_root_account(path):
    """Provision the environment-owned FTP administrator before serving requests."""
    username = os.environ.get("FTP_USER")
    password = os.environ.get("FTP_PASSWORD")
    if not username or not username.strip() or username != username.strip() or len(username) > 64:
        raise RuntimeError("FTP_USER must be configured with a valid nonempty login")
    if username.casefold() == "anonymous" or any(ord(c) < 32 or ord(c) == 127 for c in username):
        raise RuntimeError("FTP_USER must be configured with a valid nonempty login")
    if not password or not password.strip() or len(password) > 256:
        raise RuntimeError("FTP_PASSWORD must be configured with a valid nonempty password")

    # Validate both variables before creating or modifying the database.
    init_db(path)
    with closing_db(path) as conn, write_transaction(conn):
        registered = conn.execute(
            "SELECT u.* FROM root_account r JOIN users u ON u.id=r.user_id WHERE r.singleton=1"
        ).fetchone()
        matching = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        # Retire the obsolete generated administrator when upgrading an existing
        # pre-environment deployment; only accounts identified by its audit marker.
        old_bootstrap = conn.execute(
            """SELECT DISTINCT u.* FROM audit a JOIN users u ON u.id=a.user_id
               WHERE a.operation='bootstrap' AND a.source='panel' AND u.role='admin'"""
        ).fetchall() if registered is None else []
        if registered is not None and matching is not None and registered["id"] != matching["id"]:
            raise RuntimeError("FTP_USER conflicts with another existing account")
        root = registered or matching or (old_bootstrap[0] if len(old_bootstrap) == 1 else None)
        if root is None:
            encoded = PASSWORD_HASHER.hash(password)
            root_id = allocate_id(conn, "users")
            conn.execute(
                "INSERT INTO users(id,username,display_name,password_hash,role,active,created_at) VALUES(?,?,?,?,?,1,?)",
                (root_id, username, "Administrator", encoded, "admin", utc_now()),
            )
            audit(conn, username, "root.provision", detail="Environment administrator provisioned", source="panel")
        else:
            root_id = root["id"]
            password_matches = verify_password(root["password_hash"], password)
            identity_changed = root["username"] != username or root["role"] != "admin" or not root["active"]
            needs_rehash = password_matches and PASSWORD_HASHER.check_needs_rehash(root["password_hash"])
            if identity_changed or not password_matches or needs_rehash:
                encoded = PASSWORD_HASHER.hash(password) if not password_matches or needs_rehash else root["password_hash"]
                conn.execute("UPDATE users SET username=?,password_hash=?,role='admin',active=1 WHERE id=?",
                             (username, encoded, root_id))
                conn.execute("DELETE FROM sessions WHERE user_id=?", (root_id,))
                audit(conn, username, "root.sync", detail="Environment administrator synchronized", source="panel")
        conn.execute("INSERT OR IGNORE INTO root_account(singleton,user_id) VALUES(1,?)", (root_id,))
        for previous in old_bootstrap:
            if previous["id"] != root_id:
                conn.execute("UPDATE users SET active=0 WHERE id=?", (previous["id"],))
                conn.execute("DELETE FROM sessions WHERE user_id=?", (previous["id"],))
                audit(conn, username, "root.migrate", detail="Previous generated administrator disabled", source="panel")
        return root_id, username


@contextmanager
def closing_db(path):
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()

