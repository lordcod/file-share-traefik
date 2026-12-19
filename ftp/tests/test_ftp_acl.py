import ftplib
import io
import json
import os
import socket
import ssl
import time
import tempfile
import threading
import unittest
from pathlib import Path

from pyftpdlib.ioloop import IOLoop
from pyftpdlib.servers import FTPServer

from ftp.server import (
    AutoMkdirFTPHandler, PanelAuthorizer, STAGE_PREFIX,
    configured_handler, make_tls_handler,
)
from shared.acl import PASSWORD_HASHER, check_access, connect


class FTPACLIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = PASSWORD_HASHER.hash("managed-test-password")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "public"
        self.root.mkdir()
        self.db_path = Path(self.tmp.name) / "panel.sqlite3"
        self.db = connect(self.db_path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT UNIQUE,
                display_name TEXT, password_hash TEXT, role TEXT, active INTEGER,
                created_at TEXT);
            CREATE TABLE rules(id INTEGER PRIMARY KEY, user_id INTEGER,
                scope_prefix TEXT, pattern TEXT, effect TEXT, permissions TEXT,
                created_at TEXT);
            CREATE TABLE audit(id INTEGER PRIMARY KEY, created_at TEXT,
                username TEXT, user_id INTEGER, operation TEXT, path TEXT,
                target_path TEXT, allowed INTEGER, detail TEXT, ip TEXT, source TEXT);
        """)
        self.db.execute(
            "INSERT INTO users VALUES (1,'managed','Managed',?,'ftp',1,'now')",
            (self.password_hash,))
        self.db.execute(
            "INSERT INTO users VALUES (2,'disabled','Disabled',?,'ftp',0,'now')",
            (self.password_hash,))
        self.db.execute(
            "INSERT INTO users VALUES (3,'admin','Admin',?,'admin',1,'now')",
            (self.password_hash,))
        self.db.execute(
            "INSERT INTO users VALUES (4,'operator','Operator',?,'operator',1,'now')",
            (self.password_hash,))
        self.db.execute(
            "INSERT INTO users VALUES (5,'viewer','Viewer',?,'viewer',1,'now')",
            (self.password_hash,))
        self.allowed = self.root / "2026" / "series" / "meet"
        self.allowed.mkdir(parents=True)
        self.other = self.root / "2027" / "other" / "meet"
        self.other.mkdir(parents=True)
        (self.allowed / "existing.html").write_bytes(b"old")
        (self.other / "public.html").write_bytes(b"public")
        (self.root / ".env").write_bytes(b"dummy fixture")
        handler = type("TestHandler", (AutoMkdirFTPHandler,), {})
        handler.authorizer = PanelAuthorizer(
            str(self.root), "legacy", "legacy-test-password", str(self.db_path))
        self.start_server(handler)

    def start_server(self, handler):
        handler.auth_failed_timeout = 0.01
        self.server = FTPServer(("127.0.0.1", 0), handler, ioloop=IOLoop())
        self.port = self.server.socket.getsockname()[1]
        server = self.server
        stop = threading.Event()
        self.stop_event = stop
        def run():
            try:
                while not stop.is_set():
                    server.ioloop.loop(timeout=0.05, blocking=False)
            finally:
                server.close_all()
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.stop_event.set()
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive(), "FTP test server did not stop")

    def login(self, username="managed", password="managed-test-password"):
        ftp = ftplib.FTP()
        self.addCleanup(ftp.close)
        ftp.connect("127.0.0.1", self.port, timeout=5)
        ftp.login(username, password)
        return ftp

    def rule(self, operations, pattern="^/2026/series/meet/.*$",
             scope="/2026/series/meet", effect="allow"):
        permissions = {op: op in operations for op in
                       ("create", "replace", "mkdir", "delete", "rename")}
        self.db.execute(
            "INSERT INTO rules(user_id,scope_prefix,pattern,effect,permissions,created_at)"
            " VALUES(1,?,?,?,?, 'now')",
            (scope, pattern, effect, json.dumps(permissions)))

    def upload(self, ftp, path, data=b"new", command="STOR", rest=None):
        return ftp.storbinary(command + " " + path, io.BytesIO(data), rest=rest)

    def test_default_deny_and_public_reads(self):
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "new.html")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "existing.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.cwd("/new/path")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("RETR /.env")
        self.assertNotIn(".env", ftp.nlst("/"))
        with self.assertRaises(ftplib.error_perm):
            ftp.delete("existing.html")
        out = io.BytesIO()
        ftp.retrbinary("RETR /2027/other/meet/public.html", out.write)
        self.assertEqual(out.getvalue(), b"public")
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
        self.assertFalse((self.root / "new").exists())

    def test_create_replace_append_resume_and_scope(self):
        self.rule({"create", "mkdir"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet/subdir")
        self.upload(ftp, "a.html", b"new")
        self.assertEqual((self.allowed / "subdir" / "a.html").read_bytes(), b"new")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "a.html", b"x")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "a.html", b"x", command="APPE")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "a.html", b"x", rest=1)
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "/2027/other/meet/a.html")
        self.rule({"replace"})
        self.upload(ftp, "a.html", b"first")
        self.upload(ftp, "a.html", b"!", command="APPE")
        self.upload(ftp, "a.html", b"LAST", rest=1)
        self.assertEqual((self.allowed / "subdir" / "a.html").read_bytes(), b"fLAST!")
        self.assertFalse(list(self.root.rglob(STAGE_PREFIX + "*")))

    def test_splash_style_nested_publish_and_permission_facts(self):
        self.rule({"create", "replace", "mkdir", "rename"},
                  pattern="^/2028/GNP/[^/]+/.*$", scope="/2028/GNP")
        ftp = self.login()
        ftp.cwd("/2028")
        ftp.cwd("GNP")
        ftp.cwd("01")
        self.upload(ftp, "index.html", b"first")
        self.upload(ftp, "html/session1.html", b"session")
        self.upload(ftp, "index.html", b"second")
        facts = dict(ftp.mlsd())
        self.assertIn("w", facts["index.html"]["perm"])
        self.assertIn("f", facts["index.html"]["perm"])
        self.assertNotIn("d", facts["index.html"]["perm"])
        self.assertIn("c", facts["html"]["perm"])
        self.assertIn("m", facts["html"]["perm"])
        self.upload(ftp, "index.tmp", b"third")
        ftp.rename("index.tmp", "index.html")
        self.assertEqual((self.root / "2028/GNP/01/index.html").read_bytes(),
                         b"third")
        self.assertEqual((self.root / "2028/GNP/01/html/session1.html").read_bytes(),
                         b"session")

    def test_pending_upload_cannot_be_replaced_by_another_transfer(self):
        self.rule({"create", "replace"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        ftp.voidcmd("TYPE I")
        ftp.sendcmd("PASV")
        self.assertTrue(ftp.sendcmd("STOR existing.html").startswith("150"))
        with self.assertRaises(ftplib.error_temp):
            ftp.sendcmd("RETR existing.html")
        ftp.sendcmd("ABOR")
        self.upload(ftp, "existing.html", b"updated")
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"updated")
        self.assertFalse(list(self.root.rglob(STAGE_PREFIX + "*")))

    def test_passive_timeout_does_not_strand_queued_upload(self):
        from ftp.server import PublicationPassiveDTP
        handler = self.server.handler
        handler.passive_dtp = type("ShortTimeoutPassiveDTP",
                                   (PublicationPassiveDTP,), {"timeout": 0.1})
        self.rule({"replace"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        ftp.voidcmd("TYPE I")
        ftp.sendcmd("PASV")
        self.assertTrue(ftp.sendcmd("STOR existing.html").startswith("150"))
        with self.assertRaises(ftplib.error_temp):
            ftp.voidresp()
        self.assertFalse(list(self.root.rglob(STAGE_PREFIX + "*")))
        self.upload(ftp, "existing.html", b"retry")
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"retry")

    def test_allowed_competition_with_denied_sibling_creates_ancestors(self):
        self.rule({"create", "mkdir"}, pattern="^/2029/GNP/01/.*$",
                  scope="/2029/GNP/01")
        self.rule({"mkdir", "create"}, pattern="^/2029/GNP/02/.*$",
                  scope="/2029/GNP/02", effect="deny")
        ftp = self.login()
        ftp.cwd("/2029/GNP/01")
        self.upload(ftp, "results/index.html", b"allowed")
        with self.assertRaises(ftplib.error_perm):
            ftp.cwd("/2029/GNP/02")
        self.assertEqual((self.root / "2029/GNP/01/results/index.html").read_bytes(),
                         b"allowed")
        self.assertFalse((self.root / "2029/GNP/02").exists())

    def test_rename_delete_metadata_and_explicit_deny(self):
        self.rule({"create", "rename", "delete", "replace", "mkdir"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        self.upload(ftp, "a.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("a.html", "/2027/other/meet/a.html")
        ftp.rename("a.html", "b.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("SITE CHMOD 777 b.html")
        ftp.sendcmd("MFMT 20261218000000 b.html")
        self.rule({"delete"}, effect="deny")
        with self.assertRaises(ftplib.error_perm):
            ftp.delete("b.html")
        ftp.mkd("empty")
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("empty", "another")
        self.assertTrue((self.allowed / "b.html").exists())
        records = self.db.execute(
            "SELECT operation,path,target_path,allowed FROM audit WHERE source='ftp'"
        ).fetchall()
        self.assertIn(("rename", "/2026/series/meet/a.html",
                       "/2027/other/meet/a.html", 0), [tuple(r) for r in records])
        self.assertIn(("rename", "/2026/series/meet/a.html",
                       "/2026/series/meet/b.html", 1), [tuple(r) for r in records])

    def test_rename_separate_grants_allow_cross_meet(self):
        source = "/2026/series/meet/existing.html"
        target = "/2027/other/meet/moved.html"
        self.rule({"rename"})
        self.rule({"rename"}, pattern="^/2027/other/meet/.*$",
                  scope="/2027/other/meet")
        self.assertTrue(check_access(self.db, "managed", "rename", source, source))
        self.assertTrue(check_access(self.db, "managed", "rename", target, target))
        self.assertTrue(check_access(self.db, "managed", "rename", source, target))
        ftp = self.login()
        ftp.rename(source, target)
        self.assertEqual((self.other / "moved.html").read_bytes(), b"old")
        self.assertFalse((self.allowed / "existing.html").exists())

    def test_rename_wildcard_and_canonical_paths(self):
        for pattern in ("^/[0-9]{4}/[^/]+/[^/]+/.*$", "^/.*$"):
            with self.subTest(pattern=pattern):
                self.db.execute("DELETE FROM rules")
                self.rule({"rename", "replace"}, pattern=pattern, scope="/")
                source = "/2026/series/meet/existing.html"
                for target in ("/2026/series/meet2/moved.html",
                               "/2026/another/meet/moved.html",
                               "/2027/series/meet/moved.html"):
                    self.assertTrue(check_access(
                        self.db, "managed", "rename", source, target), target)
                self.assertTrue(check_access(
                    self.db, "managed", "rename", source,
                    "/2026/series/meet/sub/moved.html"))
        for relative in ("2026/series/meet2", "2026/another/meet",
                         "2027/series/meet"):
            (self.root / relative).mkdir(parents=True)
        (self.allowed / "sub").mkdir()
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        for target in ("../meet2/moved.html", "../../another/meet/moved.html",
                       "../../../2027/series/meet/moved.html",
                       "sub/../../meet2/moved.html"):
            with self.subTest(target=target):
                ftp.rename("existing.html", target)
                ftp.rename(target, "existing.html")
        ftp.rename("existing.html", "sub/moved.html")
        ftp.rename("sub/moved.html", "sub/../renamed.html")
        self.assertEqual((self.allowed / "renamed.html").read_bytes(), b"old")
        self.assertFalse((self.allowed / "existing.html").exists())
        self.assertFalse(list(self.root.rglob("moved.html")))

    def test_rename_cross_scope_denies_either_endpoint(self):
        source = "/2026/series/meet/existing.html"
        target = "/2027/other/meet/moved.html"
        self.rule({"rename"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        self.assertFalse(check_access(self.db, "managed", "rename", source, target))
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("existing.html", "../../../2027/other/meet/moved.html")
        self.rule({"rename"}, pattern="^/[0-9]{4}/[^/]+/[^/]+/.*$", scope="/")
        for pattern, scope in (
                ("^/2027/other/meet/.*$", "/2027/other/meet"),
                ("^/2026/series/meet/.*$", "/2026/series/meet")):
            with self.subTest(scope=scope):
                self.rule({"rename"}, pattern=pattern, scope=scope, effect="deny")
                self.assertFalse(check_access(self.db, "managed", "rename", source, target))
                with self.assertRaises(ftplib.error_perm):
                    ftp.rename(source, target)
                self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
                self.assertFalse((self.other / "moved.html").exists())
                self.db.execute("DELETE FROM rules WHERE effect='deny'")
        ftp.rename(source, target)
        self.assertEqual((self.other / "moved.html").read_bytes(), b"old")

    def test_rename_rechecks_rules_and_consumes_rejected_rnto(self):
        self.rule({"rename"}, pattern="^/.*$", scope="/")
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        self.assertTrue(ftp.sendcmd("RNFR existing.html").startswith("350"))
        self.rule({"rename"}, effect="deny")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("RNTO renamed.html")
        self.db.execute("DELETE FROM rules WHERE effect='deny'")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("RNTO renamed.html")
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
        self.assertFalse((self.allowed / "renamed.html").exists())
        ftp.rename("existing.html", "renamed.html")
        self.assertEqual((self.allowed / "renamed.html").read_bytes(), b"old")

    def test_rename_rejects_directory_and_symlink_paths(self):
        self.rule({"rename", "replace"}, pattern="^/.*$", scope="/")
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        (self.allowed / "sub").mkdir()
        for source in (".", "..", "/", "sub"):
            with self.subTest(source=source), self.assertRaises(ftplib.error_perm):
                ftp.sendcmd("RNFR " + source)
        try:
            (self.allowed / "link").symlink_to(self.other, target_is_directory=True)
            (self.allowed / "alias.html").symlink_to(self.other / "public.html")
        except OSError:
            self.skipTest("symlinks unavailable on this Windows host")
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("alias.html", "renamed.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("existing.html", "link/moved.html")
        self.assertTrue(ftp.sendcmd("RNFR existing.html").startswith("350"))
        (self.allowed / "existing.html").unlink()
        (self.allowed / "existing.html").symlink_to(self.other / "public.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("RNTO renamed.html")
        self.assertEqual((self.other / "public.html").read_bytes(), b"public")
        self.assertFalse((self.allowed / "renamed.html").exists())

    def test_legacy_rename_can_cross_competition_boundary(self):
        ftp = self.login("legacy", "legacy-test-password")
        ftp.rename("/2026/series/meet/existing.html",
                   "/2027/other/meet/moved.html")
        self.assertEqual((self.other / "moved.html").read_bytes(), b"old")
        self.assertFalse((self.allowed / "existing.html").exists())

    def test_revocation_during_upload_preserves_original(self):
        self.rule({"replace"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        ftp.voidcmd("TYPE I")
        with ftp.transfercmd("STOR existing.html") as data:
            data.sendall(b"partial")
            self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
            self.db.execute("UPDATE users SET active=0 WHERE id=1")
        with self.assertRaises(ftplib.error_perm):
            ftp.voidresp()
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
        self.assertFalse(list(self.root.rglob(STAGE_PREFIX + "*")))

    def test_wildcards_symlinks_and_hidden_files(self):
        self.rule({"create", "mkdir", "replace"},
                  pattern="^/[0-9]{4}/[^/]+/meet/.*$", scope="/")
        ftp = self.login()
        self.upload(ftp, "/2027/other/meet/ok.html")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "/2027/other/meet/.hidden")
        try:
            (self.allowed / "link").symlink_to(self.other, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks unavailable on this Windows host")
        self.assertNotIn("link", ftp.nlst("/2026/series/meet"))
        with self.assertRaises(ftplib.error_perm):
            ftp.cwd("/2026/series/meet/link")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "/2026/series/meet/link/escape.html")

    def test_legacy_and_disabled_account(self):
        # The primary panel admin may have the same username as the
        # environment-configured unrestricted legacy FTP account.
        self.db.execute(
            "INSERT INTO users VALUES (6,'legacy','Primary admin',?,'admin',1,'now')",
            (self.password_hash,))
        with self.assertRaises(ftplib.error_perm):
            self.login("disabled")
        with self.assertRaises(ftplib.error_perm):
            self.login("managed", "wrong")
        for username in ("admin", "operator", "viewer"):
            with self.assertRaises(ftplib.error_perm):
                self.login(username)
        with self.assertRaises(ftplib.error_perm):
            self.login("legacy", "managed-test-password")
        ftp = self.login("legacy", "legacy-test-password")
        ftp.cwd("/legacy/automatic/directory")
        self.upload(ftp, "nested/result.html")
        self.assertEqual(
            (self.root / "legacy/automatic/directory/nested/result.html").read_bytes(),
            b"new")
        self.upload(ftp, "nested/result.html", b"again")
        self.assertEqual(
            (self.root / "legacy/automatic/directory/nested/result.html").read_bytes(),
            b"again")
        rows = self.db.execute(
            "SELECT operation,allowed FROM audit WHERE username='legacy' AND path=?",
            ("/legacy/automatic/directory/nested/result.html",)).fetchall()
        self.assertIn(("create", 1), [tuple(r) for r in rows])
        self.assertIn(("replace", 1), [tuple(r) for r in rows])
        ftp.rename("nested/result.html", "renamed.html")
        ftp.delete("renamed.html")
        ftp.rmd("nested")

    def test_database_unavailable_legacy_still_works(self):
        self.server.handler.authorizer.database = str(self.root / "missing.sqlite3")
        with self.assertRaises(ftplib.error_perm):
            self.login()
        ftp = self.login("legacy", "legacy-test-password")
        self.upload(ftp, "legacy/works.html")
        self.assertFalse((self.root / "missing.sqlite3").exists())

    def test_rename_cannot_replace_without_replace_right(self):
        self.rule({"create", "rename"})
        ftp = self.login()
        ftp.cwd("/2026/series/meet")
        self.upload(ftp, "new.html")
        with self.assertRaises(ftplib.error_perm):
            ftp.rename("new.html", "existing.html")
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
        self.assertTrue((self.allowed / "new.html").exists())

    def test_require_tls_blocks_plain_managed_only(self):
        self.server.handler.authorizer.require_tls_for_managed = True
        with self.assertRaises(ftplib.error_perm):
            self.login()
        ftp = self.login("legacy", "legacy-test-password")
        self.upload(ftp, "legacy.html")

    def test_refused_plain_account_switch_drops_legacy_auth(self):
        self.server.handler.authorizer.require_tls_for_managed = True
        ftp = self.login("legacy", "legacy-test-password")
        with self.assertRaises(ftplib.error_perm):
            ftp.sendcmd("USER managed")
        with self.assertRaises(ftplib.error_perm):
            ftp.cwd("/should-not-exist")
        self.assertFalse((self.root / "should-not-exist").exists())
        ftp.login("legacy", "legacy-test-password")
        ftp.cwd("/legacy-works")

    def test_bad_certificate_keeps_plain_legacy(self):
        self.assertIs(configured_handler(str(self.root / "missing.pem")),
                      AutoMkdirFTPHandler)
        self.server.handler.authorizer.require_tls_for_managed = True
        with self.assertRaises(ftplib.error_perm):
            self.login()
        ftp = self.login("legacy", "legacy-test-password")
        self.upload(ftp, "works.html")

    def test_locked_database_does_not_stall_unrestricted_ftp(self):
        self.db.execute("BEGIN EXCLUSIVE")
        try:
            started = time.monotonic()
            ftp = self.login("legacy", "legacy-test-password")
            self.upload(ftp, "locked.html", b"works")
            self.assertLess(time.monotonic() - started, 2.5)
        finally:
            self.db.execute("ROLLBACK")
        self.assertEqual((self.root / "locked.html").read_bytes(), b"works")

    def start_tls_server(self):
        from datetime import datetime, timedelta, timezone
        from ipaddress import ip_address
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID

        self.stop_server()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName(
                    [x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
                .sign(key, hashes.SHA256()))
        certfile = Path(self.tmp.name) / "cert.pem"
        keyfile = Path(self.tmp.name) / "key.pem"
        certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        handler = make_tls_handler(str(certfile), str(keyfile))
        handler.authorizer = PanelAuthorizer(
            str(self.root), "legacy", "legacy-test-password",
            str(self.db_path), True)
        self.start_server(handler)
        return ssl.create_default_context(cafile=str(certfile))

    def test_ftps_managed_transfer_and_plain_legacy(self):
        context = self.start_tls_server()
        with self.assertRaises(ftplib.error_perm):
            self.login()
        self.rule({"create", "replace", "mkdir", "rename"})
        ftp = ftplib.FTP_TLS(context=context)
        self.addCleanup(ftp.close)
        ftp.connect("127.0.0.1", self.port, timeout=5)
        ftp.login("managed", "managed-test-password")
        with self.assertRaises(ftplib.error_perm):
            self.upload(ftp, "/2026/series/meet/tls.html")
        ftp.prot_p()
        with self.assertRaises(ftplib.error_perm):
            ftp.prot_c()
        ftp.cwd("/2026/series/meet/tls-sub")
        self.upload(ftp, "index.html")
        self.upload(ftp, "index.tmp", b"updated")
        ftp.rename("index.tmp", "index.html")
        self.assertEqual((self.allowed / "tls-sub/index.html").read_bytes(), b"updated")
        self.upload(ftp, "/2026/series/meet/tls.html")
        self.assertEqual((self.allowed / "tls.html").read_bytes(), b"new")
        legacy = self.login("legacy", "legacy-test-password")
        self.upload(legacy, "legacy.html")

    def test_abrupt_ftps_disconnect_does_not_publish_partial_file(self):
        context = self.start_tls_server()
        self.rule({"replace"})
        ftp = ftplib.FTP_TLS(context=context)
        self.addCleanup(ftp.close)
        ftp.connect("127.0.0.1", self.port, timeout=5)
        ftp.login("managed", "managed-test-password")
        ftp.prot_p()
        ftp.cwd("/2026/series/meet")
        ftp.voidcmd("TYPE I")
        data = ftp.transfercmd("STOR existing.html")
        data.sendall(b"truncated" * 16384)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if any(path.stat().st_size > 0
                   for path in self.allowed.glob(STAGE_PREFIX + "*")):
                break
            time.sleep(0.01)
        else:
            self.fail("Server did not receive any upload data before disconnect")
        data.shutdown(socket.SHUT_RDWR)  # TCP shutdown, no TLS close_notify.
        data.close()
        with self.assertRaises((ftplib.error_temp, ftplib.error_perm)):
            ftp.voidresp()
        self.assertEqual((self.allowed / "existing.html").read_bytes(), b"old")
        self.assertFalse(list(self.root.rglob(STAGE_PREFIX + "*")))


if __name__ == "__main__":
    unittest.main()
