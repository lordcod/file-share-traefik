"""FTP publication endpoint; legacy Splash credentials and managed ACL users."""
import hmac
import logging
import os
import shutil
import tempfile
from contextlib import closing

from pyftpdlib.authorizers import AuthenticationFailed, DummyAuthorizer
from pyftpdlib.filesystems import AbstractedFS
from pyftpdlib.handlers import DTPHandler, FTPHandler
from pyftpdlib.handlers.ftp.dispatchers import PassiveDTP, ActiveDTP
from pyftpdlib.servers import FTPServer

from shared.acl import audit, check_access, connect, verify_password

LOG = logging.getLogger(__name__)
STAGE_PREFIX = ".swimtab-upload-"
FULL_PERMS = "elradfmwMT"


class PanelAuthorizer(DummyAuthorizer):
    def __init__(self, root, legacy_user, legacy_password, database=None,
                 require_tls_for_managed=False):
        super().__init__()
        self.root = os.path.realpath(root)
        self.legacy_user = legacy_user
        self.legacy_password = legacy_password
        self.database = database
        self.require_tls_for_managed = require_tls_for_managed

    def legacy(self, username):
        return bool(self.legacy_user and self.legacy_password
                    and username == self.legacy_user)

    def _user(self, username):
        if not self.database or not os.path.isfile(self.database):
            return None
        try:
            with closing(connect(self.database)) as db:
                db.execute("PRAGMA busy_timeout=200")
                return db.execute(
                    "SELECT password_hash, active FROM users WHERE username = ? AND role='ftp'",
                    (username,),
                ).fetchone()
        except Exception:
            LOG.warning("Managed FTP user lookup unavailable")
            return None

    def active(self, username):
        if self.legacy(username):
            return True
        row = self._user(username)
        return bool(row and row[1])

    def has_user(self, username):
        return self.active(username)

    def validate_authentication(self, username, password, handler):
        allowed = False
        if self.legacy(username):
            allowed = hmac.compare_digest(
                self.legacy_password.encode("utf-8"), password.encode("utf-8")
            )
        elif (username != self.legacy_user and username != "anonymous"
              and (not self.require_tls_for_managed
                   or getattr(handler, "_ssl_established", False))):
            row = self._user(username)
            if row and row[1]:
                try:
                    allowed = bool(verify_password(row[0], password))
                except Exception:
                    pass
        self.record(username, "login", "/", allowed, ip=handler.remote_ip)
        if not allowed:
            raise AuthenticationFailed("Authentication failed.")

    def get_home_dir(self, username):
        if not self.active(username):
            raise AuthenticationFailed("Authentication failed.")
        return self.root

    def get_msg_login(self, username):
        return "Login successful."

    def get_msg_quit(self, username):
        return "Goodbye."

    def get_perms(self, username):
        # MLSD facts must not imply broad managed write permissions.
        return FULL_PERMS if self.legacy(username) else "elr"

    def has_perm(self, username, perm, path=None):
        # FTPHandler enforces operation-specific policy after path conversion.
        return self.active(username) and perm in FULL_PERMS

    def allowed(self, username, operation, path, target=None):
        if self.legacy(username):
            return True
        if not self.active(username):
            return False
        try:
            with closing(connect(self.database)) as db:
                db.execute("PRAGMA busy_timeout=200")
                return bool(check_access(db, username, operation, path, target))
        except Exception:
            LOG.warning("Managed FTP ACL unavailable")
            return False

    def record(self, username, operation, path, allowed, target=None,
               detail="", ip=""):
        if not self.database or not os.path.isfile(self.database):
            return False
        try:
            with closing(connect(self.database)) as db:
                # The single FTP event loop must not block for ten seconds
                # per audit entry when the panel has a SQLite write lock.
                db.execute("PRAGMA busy_timeout=100")
                audit(db, username, operation, path, target, allowed,
                      detail=detail, ip=ip, source="ftp")
            return True
        except Exception:
            LOG.warning("FTP audit unavailable")
            return False


def safe_path(root, path, managed=True):
    """Reject symlinks in every existing component, including internal links."""
    root = os.path.abspath(root)
    path = os.path.abspath(path)
    try:
        if os.path.commonpath((root, path)) != root:
            return False
    except ValueError:
        return False
    relative = os.path.relpath(path, root)
    if relative == ".":
        return True
    current = root
    for component in relative.split(os.sep):
        if component.casefold().startswith(STAGE_PREFIX):
            return False
        if managed and (component.startswith(".") or "\\" in component
                        or ":" in component
                        or any(ord(c) < 32 or ord(c) == 127
                               for c in component)):
            return False
        current = os.path.join(current, component)
        if os.path.islink(current):
            return False
        if hasattr(os.path, "isjunction") and os.path.isjunction(current):
            return False
    return True


class PublicationFS(AbstractedFS):
    def validpath(self, path):
        return (super().validpath(path) and safe_path(
            self.root, path,
            managed=not self.cmd_channel.authorizer.legacy(
                self.cmd_channel.username)))

    def listdir(self, path):
        return [name for name in super().listdir(path)
                if self.validpath(os.path.join(path, name))]

    def format_mlsx(self, basedir, listing, perms, facts, ignore_err=True):
        handler = self.cmd_channel
        if not handler._managed() or "perm" not in facts:
            yield from super().format_mlsx(
                basedir, listing, perms, facts, ignore_err)
            return
        # Report actual per-path permissions. Several FTP clients use MLSD
        # permission facts to decide whether to upload or replace files.
        for name in listing:
            path = os.path.join(basedir, name)
            if not self.validpath(path):
                continue
            actual = "elr"
            if os.path.isdir(path):
                if handler._permit("mkdir", path):
                    actual += "m"
                if handler._permit("create", os.path.join(path, "upload")):
                    actual += "w"
                if handler._permit("delete", path):
                    actual += "d"
            else:
                if handler._permit("replace", path):
                    actual += "awT"
                if handler._permit("delete", path):
                    actual += "d"
                if handler._permit("rename", path, path):
                    actual += "f"
            yield from super().format_mlsx(
                basedir, [name], actual, facts, ignore_err)


class PublicationDTP(DTPHandler):
    def handle_close(self):
        stage = getattr(self.cmd_channel, "_upload", None)
        if stage and self.receive and self.cmd_channel.authorizer.require_tls_for_managed:
            from OpenSSL import SSL
            if (not isinstance(self.socket, SSL.Connection)
                    or not self.socket.get_shutdown() & SSL.RECEIVED_SHUTDOWN):
                self.transfer_finished = False
                self._resp = ("426 Incomplete TLS upload.", LOG.warning)
                self._error = True  # Do not attempt SSL_shutdown on dead peer.
                self.close()
                return
        super().handle_close()

    def close(self):
        if not self._closed and self.file_obj is not None:
            handler = self.cmd_channel
            stage = getattr(handler, "_upload", None)
            if stage and self.file_obj.name == stage["temporary"]:
                try:
                    self.file_obj.close()
                    if not self.transfer_finished:
                        handler._discard_upload("transfer interrupted")
                        if (not self._resp
                                and not getattr(handler, "_aborting_upload", False)
                                and not getattr(self, "_handshake_failure_reported", False)):
                            self._resp = ("426 Upload interrupted.", LOG.warning)
                    else:
                        handler._publish_upload()
                except Exception:
                    handler._discard_upload("publication failed")
                    self.transfer_finished = False
                    self._resp = ("550 Publication failed.", LOG.warning)
            else:
                legacy = getattr(handler, "_legacy_upload", None)
                if legacy and self.file_obj.name == legacy["file"]:
                    handler._legacy_upload = None
                    handler._record(
                        legacy["operation"], legacy["path"],
                        self.transfer_finished,
                        detail="legacy transfer complete" if self.transfer_finished
                        else "legacy transfer interrupted",
                        username=legacy["username"])
                elif self.receive and self.cmd == "STOU":
                    handler._record("create", handler._path(self.file_obj.name),
                                    self.transfer_finished,
                                    detail="legacy unique upload")
        super().close()


class PublicationPassiveDTP(PassiveDTP):
    def handle_timeout(self):
        super().handle_timeout()
        handler = self.cmd_channel
        if handler._dtp_acceptor is self:
            handler._dtp_acceptor = None
        handler._discard_queued_upload("passive connection timed out")


class PublicationActiveDTP(ActiveDTP):
    def handle_timeout(self):
        super().handle_timeout()
        self._cancel_queued()

    def handle_close(self):
        super().handle_close()
        self._cancel_queued()

    def _cancel_queued(self):
        handler = self.cmd_channel
        if handler._dtp_connector is self:
            handler._dtp_connector = None
        handler._discard_queued_upload("active connection failed")


class AutoMkdirFTPHandler(FTPHandler):
    abstracted_fs = PublicationFS
    dtp_handler = PublicationDTP
    passive_dtp = PublicationPassiveDTP
    active_dtp = PublicationActiveDTP
    _upload = None
    _legacy_upload = None

    def _managed(self):
        return not self.authorizer.legacy(self.username)

    def _path(self, path):
        # Do not call fs2ftp: it conceals rejected symlink/dotfile paths.
        root = self.authorizer.root
        path = os.path.abspath(path)
        try:
            if os.path.commonpath((root, path)) != root:
                return "/"
        except ValueError:
            return "/"
        relative = os.path.relpath(path, root)
        return "/" if relative == "." else "/" + relative.replace(os.sep, "/")

    def _record(self, operation, path, allowed, target=None, detail="",
                username=None):
        self._audit_handled = True
        return self.authorizer.record(
            self.username if username is None else username,
            operation, path, allowed, target, detail, self.remote_ip)

    def _permit(self, operation, path, target=None, username=None):
        username = self.username if username is None else username
        managed = not self.authorizer.legacy(username)
        if not safe_path(self.authorizer.root, path, managed):
            return False
        if target is not None and not safe_path(
                self.authorizer.root, target, managed):
            return False
        if managed and operation == "rename":
            # Also reject filesystem aliases (including Windows short names)
            # rather than granting permissions against an alternate spelling.
            for candidate in (path, target):
                if candidate is None or os.path.normcase(os.path.realpath(candidate)) != (
                        os.path.normcase(os.path.abspath(candidate))):
                    return False
        return self.authorizer.allowed(
            username, operation, self._path(path),
            None if target is None else self._path(target))

    def _deny(self, operation, path, target=None, detail="ACL denied"):
        self._record(operation, self._path(path), False,
                     self._path(target) if target else None, detail)
        self.respond("550 Not enough privileges.")

    def _ensure_directory(self, path):
        root = self.authorizer.root
        if not safe_path(root, path, self._managed()):
            return False
        missing = []
        current = path
        while not os.path.isdir(current):
            if current == root or os.path.lexists(current):
                return False
            missing.append(current)
            current = os.path.dirname(current)
        # Check the whole missing chain before making any change.
        for directory in reversed(missing):
            if not self._permit("mkdir", directory):
                self._record("mkdir", self._path(directory), False)
                return False
        for directory in reversed(missing):
            try:
                os.mkdir(directory)
                self._record("mkdir", self._path(directory), True)
            except FileExistsError:
                if not os.path.isdir(directory) or not safe_path(
                        root, directory, self._managed()):
                    return False
            except OSError:
                self._record("mkdir", self._path(directory), False,
                             detail="filesystem error")
                return False
        return True

    def ftp_CWD(self, path):
        if not self._ensure_directory(path):
            self._deny("cwd", path)
            return
        result = super().ftp_CWD(path)
        self._record("cwd", self._path(path), result is not None)
        return result

    def ftp_MKD(self, path):
        if not self._permit("mkdir", path):
            self._deny("mkdir", path)
            return
        result = super().ftp_MKD(path)
        self._record("mkdir", self._path(path), result is not None)
        return result

    def ftp_DELE(self, path):
        if not self._permit("delete", path):
            self._deny("delete", path)
            return
        result = super().ftp_DELE(path)
        self._record("delete", self._path(path), result is not None)
        return result

    def ftp_RMD(self, path):
        if path == self.authorizer.root or not self._permit("delete", path):
            self._deny("delete", path)
            return
        # pyftpdlib uses rmdir: only an empty directory may be removed.
        result = super().ftp_RMD(path)
        self._record("delete", self._path(path),
                     self._last_response.startswith("250"))
        return result

    def ftp_RNFR(self, path):
        self._rnfr = None
        # Destination is unknown until RNTO, which checks both paths together.
        if path == self.authorizer.root or (self._managed()
                and not os.path.isfile(path)) or not self._permit("rename", path, path):
            self._deny("rename", path, detail="source rename denied")
            return
        result = super().ftp_RNFR(path)
        self._record("rename_from", self._path(path),
                     self._last_response.startswith("350"))
        return result

    def ftp_RNTO(self, path):
        source = self._rnfr
        if source is not None and (
                source == self.authorizer.root
                or path == self.authorizer.root
                or (self._managed() and (not os.path.isfile(source)
                    or (os.path.lexists(path) and not os.path.isfile(path))))
                or not self._permit("rename", source, path)
                or (os.path.lexists(path) and self._managed()
                    and not self._permit("replace", path))):
            self._rnfr = None
            self._deny("rename", source, path)
            return
        if source is not None and self._managed() and os.path.lexists(path):
            # os.rename does not replace existing files on every platform.
            # Both rename and replace privileges have been checked above.
            self._rnfr = None
            try:
                os.replace(source, path)
                self.respond("250 Renaming ok.")
                result = (source, path)
            except OSError:
                self.respond("550 Cannot replace destination.")
                result = None
        else:
            result = super().ftp_RNTO(path)
        if source is not None:
            self._record("rename", self._path(source), result is not None,
                         self._path(path))
        return result

    def ftp_MFMT(self, path, timeval):
        if not self._permit("replace", path):
            self._deny("replace", path, detail="MFMT denied")
            return
        result = super().ftp_MFMT(path, timeval)
        self._record("replace", self._path(path), result is not None,
                     detail="MFMT")
        return result

    def ftp_SITE_CHMOD(self, path, mode):
        if self._managed():
            self._deny("chmod", path, detail="chmod disabled")
            return
        result = super().ftp_SITE_CHMOD(path, mode)
        self._record("chmod", self._path(path), result is not None)
        return result

    def ftp_STOU(self, line):
        if self._managed():
            self._deny("create", self.fs.ftp2fs(line or self.fs.cwd),
                       detail="STOU disabled; use STOR")
            return
        path = self.fs.ftp2fs(line or self.fs.cwd)
        if not safe_path(self.authorizer.root, path, False):
            self._deny("create", path)
            return
        return super().ftp_STOU(line)

    def ftp_STOR(self, file, mode="w"):
        if self._upload is not None:
            self.respond("450 Upload already pending.")
            return
        operation = "replace" if os.path.lexists(file) else "create"
        restart = self._restart_position
        if not self._permit(operation, file):
            self._restart_position = 0
            self._deny(operation, file)
            return
        if not self._ensure_directory(os.path.dirname(file)):
            self._restart_position = 0
            self._deny(operation, file, detail="parent directory unavailable")
            return
        if not self._managed():
            result = super().ftp_STOR(file, mode)
            if result is None:
                self._record(operation, self._path(file), False,
                             detail="transfer setup failed")
            else:
                self._legacy_upload = {
                    "operation": operation, "file": file,
                    "path": self._path(file), "username": self.username,
                }
            return result
        temporary = None
        try:
            if os.path.lexists(file) and not os.path.isfile(file):
                raise OSError("destination is not a regular file")
            if restart and not os.path.isfile(file):
                raise OSError("resume requires an existing file")
            fingerprint = None
            fd, temporary = tempfile.mkstemp(
                prefix=STAGE_PREFIX, dir=os.path.dirname(file))
            os.close(fd)
            if (restart or mode == "a") and os.path.isfile(file):
                before = os.stat(file)
                fingerprint = (before.st_ino, before.st_size, before.st_mtime_ns)
                shutil.copyfile(file, temporary)
            self._upload = {
                "temporary": temporary, "file": file, "operation": operation,
                "username": self.username, "fingerprint": fingerprint,
                "path": self._path(file),
            }
            result = super().ftp_STOR(temporary, mode)
            if result is None:
                self._discard_upload("transfer setup failed")
            return result
        except OSError:
            self._restart_position = 0
            if self._upload:
                self._discard_upload("transfer setup failed")
            else:
                if temporary:
                    os.unlink(temporary)
                self._record(operation, self._path(file), False,
                             detail="transfer setup failed")
            self.respond("550 Cannot prepare upload.")

    def _discard_upload(self, detail):
        stage, self._upload = self._upload, None
        if stage:
            try:
                os.unlink(stage["temporary"])
            except FileNotFoundError:
                pass
            except OSError:
                LOG.warning("Could not remove an interrupted FTP staging file")
            self._record(stage["operation"], stage["path"], False,
                         detail=detail, username=stage["username"])

    def _discard_queued_upload(self, detail):
        if self._upload and self.data_channel is None:
            if self._in_dtp_queue is not None:
                self._in_dtp_queue[0].close()
                self._in_dtp_queue = None
            self._discard_upload(detail)

    def _publish_upload(self):
        stage = self._upload
        file, temporary = stage["file"], stage["temporary"]
        operation, username = stage["operation"], stage["username"]
        if self.username != username or not self.authenticated:
            raise OSError("account changed")
        if not self._permit(operation, file, username=username):
            raise OSError("permission changed")
        if operation != ("replace" if os.path.lexists(file) else "create"):
            raise OSError("destination changed")
        if stage["fingerprint"] is not None:
            current = os.stat(file)
            if stage["fingerprint"] != (
                    current.st_ino, current.st_size, current.st_mtime_ns):
                raise OSError("destination changed during resume")
        # Staged files must be readable by the public HTTP service.
        os.chmod(temporary, 0o644)
        if operation == "create":
            # link is atomic and never overwrites a concurrent publication.
            os.link(temporary, file)
            os.unlink(temporary)
        else:
            os.replace(temporary, file)
        self._upload = None
        self._record(operation, stage["path"], True, username=username)

    def ftp_USER(self, line):
        if self._upload:
            self.respond("450 Finish current upload first.")
            return
        if (self.authorizer.require_tls_for_managed
                and not self.authorizer.legacy(line)
                and not getattr(self, "_ssl_established", False)):
            # A refused account switch must not leave the previous
            # unrestricted account authenticated on this connection.
            self.flush_account()
            self.authorizer.record(
                line, "login", "/", False, detail="TLS required",
                ip=self.remote_ip)
            self.respond("534 TLS required for managed accounts.")
            return
        return super().ftp_USER(line)

    def ftp_REIN(self, line):
        if self._upload:
            self.respond("450 Finish current upload first.")
            return
        return super().ftp_REIN(line)

    def ftp_ABOR(self, line):
        if self._upload and self.data_channel is not None:
            # Do not let an asynchronous SSL shutdown retain the staging
            # handle after ABOR. A cancelled upload must never be published.
            self.data_channel.transfer_finished = False
            if hasattr(self.data_channel, "_error"):
                self.data_channel._error = True
        self._aborting_upload = True
        try:
            result = super().ftp_ABOR(line)
        finally:
            self._aborting_upload = False
        self._discard_queued_upload("transfer aborted")
        return result

    def pre_process_command(self, line, cmd, arg):
        self._audit_handled = False
        return super().pre_process_command(line, cmd, arg)

    def process_command(self, cmd, *args, **kwargs):
        if self._upload and cmd in {"PASV", "EPSV", "PORT", "EPRT",
                                     "LIST", "NLST", "MLSD", "RETR",
                                     "STOR", "APPE", "STOU", "PROT"}:
            self.respond("450 Finish or abort current upload first.")
            self.log_cmd(cmd, args[0] if args else "", 450, "Upload pending")
            return
        if (self.authenticated and self._managed()
                and self.authorizer.require_tls_for_managed
                and not getattr(self, "_prot", False)
                and cmd in {"PASV", "EPSV", "PORT", "EPRT", "LIST", "NLST",
                            "MLSD", "RETR", "STOR", "APPE", "STOU"}):
            self.respond("534 TLS required on the data channel.")
            self.log_cmd(cmd, args[0] if args else "", 534, "TLS required")
            return
        return super().process_command(cmd, *args, **kwargs)

    def log_cmd(self, cmd, arg, respcode, respstr):
        super().log_cmd(cmd, arg, respcode, respstr)
        if not self.authenticated or self._audit_handled:
            return
        operations = {
            "CWD": "cwd", "XCWD": "cwd", "CDUP": "cwd", "XCUP": "cwd",
            "LIST": "list", "NLST": "list", "MLSD": "list",
            "MLST": "list", "STAT": "list", "SIZE": "list",
            "MDTM": "list", "RETR": "read",
            "MKD": "mkdir", "XMKD": "mkdir", "RMD": "delete",
            "XRMD": "delete", "DELE": "delete", "RNFR": "rename_from",
            "RNTO": "rename", "STOU": "create", "MFMT": "replace",
            "SITE CHMOD": "chmod",
        }
        operation = operations.get(cmd)
        if cmd in {"STOR", "APPE"}:
            if respcode in {125, 150}:
                return  # Final upload status is recorded by the data channel.
            operation = "replace" if os.path.lexists(arg) else "create"
            if respcode >= 400:
                self._restart_position = 0
        if operation is None:
            return
        if cmd == "RNTO" and respcode >= 400:
            source, self._rnfr = self._rnfr, None
            if source:
                self._record(operation, self._path(source), False,
                             self._path(arg), "command rejected")
                return
        if cmd == "RNFR" and respcode >= 400:
            self._rnfr = None
        self._record(operation, self._path(arg) if arg else "/",
                     respcode < 400,
                     detail="command rejected" if respcode >= 400 else "")

    def close(self):
        try:
            if self._upload and self.data_channel is not None:
                # The control connection is closing: abandon an unfinished
                # upload immediately instead of waiting for TLS shutdown.
                if not self.data_channel.transfer_finished:
                    self.data_channel._error = True
            super().close()
        finally:
            if self._closed and self._upload:
                self._discard_upload("connection closed")
            if self._closed and self._legacy_upload:
                legacy, self._legacy_upload = self._legacy_upload, None
                self._record(legacy["operation"], legacy["path"], False,
                             detail="legacy connection closed",
                             username=legacy["username"])


def make_tls_handler(certfile, keyfile=None):
    from pyftpdlib.handlers import TLS_DTPHandler, TLS_FTPHandler

    class SecurePublicationDTP(TLS_DTPHandler, PublicationDTP):
        def handle_failed_ssl_handshake(self):
            self._handshake_failure_reported = True
            return super().handle_failed_ssl_handshake()

    class SecurePublicationHandler(AutoMkdirFTPHandler, TLS_FTPHandler):
        dtp_handler = SecurePublicationDTP
        tls_control_required = False  # Legacy Splash can still use plain FTP.
        tls_data_required = False

        def process_command(self, cmd, *args, **kwargs):
            if (self.authenticated and self._managed()
                    and self.authorizer.require_tls_for_managed
                    and self.data_channel is not None
                    and cmd in {"STOR", "APPE", "STOU", "RETR", "LIST",
                                "NLST", "MLSD"}):
                from OpenSSL import SSL
                if not isinstance(self.data_channel.socket, SSL.Connection):
                    self.respond("534 Reopen the data channel with PROT P.")
                    self.log_cmd(cmd, args[0] if args else "", 534,
                                 "Clear data channel")
                    return
            return super().process_command(cmd, *args, **kwargs)

        def ftp_PROT(self, line):
            if (self.authenticated and self._managed()
                    and self.authorizer.require_tls_for_managed
                    and line.upper() == "C"):
                self.respond("534 Managed accounts require PROT P.")
                return
            return super().ftp_PROT(line)

    SecurePublicationHandler.certfile = certfile
    SecurePublicationHandler.keyfile = keyfile or certfile
    SecurePublicationHandler.ssl_context = None
    # Validate certificate/key at startup, before accepting connections.
    SecurePublicationHandler.get_ssl_context()
    return SecurePublicationHandler


def configured_handler(certfile, keyfile=None):
    if certfile:
        try:
            return make_tls_handler(certfile, keyfile)
        except Exception:
            # A missing, corrupt or mismatched certificate must not disable
            # the unrestricted Splash account. Managed logins remain closed.
            LOG.error("FTPS certificate unavailable; managed FTP disabled")
    else:
        LOG.warning("No FTPS certificate configured; managed FTP disabled")
    return AutoMkdirFTPHandler


def main():
    logging.basicConfig(level=logging.INFO)
    root = os.getenv("FTP_ROOT", "/srv/ftp")
    os.makedirs(root, exist_ok=True)
    certfile = os.getenv("FTP_TLS_CERTFILE")
    keyfile = os.getenv("FTP_TLS_KEYFILE")
    handler = configured_handler(certfile, keyfile)
    require_tls = True
    handler.authorizer = PanelAuthorizer(
        root, os.getenv("FTP_USER", "ftpdeploy"),
        os.getenv("FTP_PASSWORD"), os.getenv("PANEL_DATABASE"), require_tls)
    handler.passive_ports = range(
        int(os.getenv("FTP_PASSIVE_MIN_PORT", "40000")),
        int(os.getenv("FTP_PASSIVE_MAX_PORT", "40019")) + 1)
    handler.masquerade_address = os.getenv("FTP_PASV_ADDRESS") or None
    FTPServer(("0.0.0.0", 21), handler).serve_forever()


if __name__ == "__main__":
    main()
