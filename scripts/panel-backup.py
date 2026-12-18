#!/usr/bin/env python3
"""Consistent SQLite snapshot for SwimTab Panel, safe while the panel is online.

Run on the VPS host, not in the publicly served FTP tree. No shell expansion,
passwords, SQL dumps or external network access required.
"""

import argparse
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def backup(db: Path, destination: Path, retain_days: int = 14) -> Path:
    db = db.resolve(strict=True)
    if not db.is_file():
        raise ValueError(f"Not a database file: {db}")
    # Refuse to create an empty-looking backup of an incorrect path.
    with closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)) as original:
        if original.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Database failed PRAGMA quick_check")
        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(destination, 0o700)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        result = destination / f"panel-{timestamp}.sqlite3"
        if result.exists():
            raise FileExistsError(f"Backup already exists: {result}")

        old_umask = os.umask(0o077)
        try:
            handle, filename = tempfile.mkstemp(prefix=".panel-backup-", suffix=".sqlite3", dir=destination)
            os.close(handle)
        finally:
            os.umask(old_umask)

        staging = Path(filename)
        try:
            with closing(sqlite3.connect(staging)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Snapshot failed PRAGMA quick_check")
            os.chmod(staging, 0o600)
            staging.replace(result)
        finally:
            staging.unlink(missing_ok=True)

    # Only delete old backups from this tool. Other files are never removed.
    if retain_days > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=retain_days)
        for item in destination.glob("panel-????????T??????Z.sqlite3"):
            try:
                created = datetime.strptime(item.name, "panel-%Y%m%dT%H%M%SZ.sqlite3").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if created < cutoff and item.is_file() and not item.is_symlink():
                item.unlink()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Back up the SwimTab Panel SQLite database")
    parser.add_argument("--database", type=Path, default=Path("private/panel-state/panel.sqlite3"))
    parser.add_argument("--destination", type=Path, default=Path("private/panel-backups"))
    parser.add_argument("--retain-days", type=int, default=14)
    args = parser.parse_args()
    if args.retain_days < 0 or args.retain_days > 3650:
        parser.error("--retain-days must be between 0 and 3650")
    location = backup(args.database, args.destination, args.retain_days)
    print(f"Verified SQLite snapshot: {location}")


if __name__ == "__main__":
    main()
