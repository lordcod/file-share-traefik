#!/usr/bin/env python3
"""Upgrade one legacy generated athlete page, preserving its embedded dataset.

Run inside panel-api with PYTHONPATH=/app; take a backup before --apply.
Does not read or modify the original Splash index.html or a new-format page.
"""
import argparse
import os
from pathlib import Path
import re

from backend.athlete_pages.model import CompetitionSnapshot
from backend.athlete_pages.storage import publication_location, publish_snapshot
from backend.db import closing_db, database_path, write_transaction


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('publication_id')
    args.add_argument('--apply', action='store_true')
    options = args.parse_args()
    root = Path(os.getenv('PANEL_PUBLIC_ROOT', '/srv/ftp'))
    with closing_db(database_path()) as conn, write_transaction(conn):
        folder = publication_location(root, options.publication_id)
        page = folder / 'athletes.html'
        data = folder / 'athletes.json'
        if data.exists() or data.is_symlink():
            raise SystemExit('Structured publication already exists; not replacing it.')
        if not page.is_file() or page.is_symlink() or page.stat().st_size > 32 * 1024 * 1024:
            raise SystemExit('Missing or invalid legacy page.')
        html = page.read_text(encoding='utf-8')
        match = re.search(r'<script type="application/json" id="swimtab-data">(.*?)</script>', html, re.DOTALL)
        if not match or 'SwimTab athlete search and start lists' not in html:
            raise SystemExit('Not a recognized generated legacy page.')
        snapshot = CompetitionSnapshot.model_validate_json(match.group(1))
        print(f'{options.publication_id}: {len(snapshot.athletes)} athletes, {len(snapshot.starts)} starts')
        if options.apply:
            path, result, changed = publish_snapshot(root, options.publication_id, snapshot, 'lenex')
            print(f'Migrated: {path}, {result["revision"]}, changed={changed}')


if __name__ == '__main__':
    main()
