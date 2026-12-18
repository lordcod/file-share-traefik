#!/usr/bin/env python3
"""List SHA256 of deployable source files, omitting secrets and generated data.

Run from the repository root on the workstation and VPS; compare path hashes.
Only code/config/templates are included. Never inspect .env, private/ or data/.
"""

import hashlib
import os
from pathlib import Path


SOURCE_DIRS = ("backend", "shared", "ftp", "desk", "panel", "scripts", "docs", "systemd")
TOP_FILES = ("docker-compose.yml", "README.md", ".env.example", ".gitignore", ".dockerignore")
SKIP_DIRS = {".git", "node_modules", "dist", ".review", ".deploy", ".qa-venv",
             "__pycache__", ".pytest_cache", ".vite", "coverage", "private", "data"}
SKIP_NAMES = {".env", "Thumbs.db", ".DS_Store"}


def included(path):
    return (path.is_file() and not path.is_symlink() and path.name not in SKIP_NAMES
            and (not path.name.startswith(".env") or path.name == ".env.example")
            and path.suffix.lower() not in {".pem", ".key", ".p12", ".pfx"}
            and not path.name.endswith((".pyc", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm")))


def manifest():
    for top in TOP_FILES:
        candidate = Path(top)
        if included(candidate):
            yield candidate
    for top in SOURCE_DIRS:
        if not Path(top).is_dir():
            continue
        for folder, dirs, files in os.walk(top, followlinks=False):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not (Path(folder) / d).is_symlink()]
            for name in files:
                candidate = Path(folder) / name
                if included(candidate):
                    yield candidate


if __name__ == "__main__":
    for path in sorted(manifest()):
        print(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + path.as_posix())
