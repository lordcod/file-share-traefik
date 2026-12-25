#!/usr/bin/env python3
"""Update the UI of published «Мой старт» pages; preserve every JSON and index.html.

Run inside panel-api with PYTHONPATH=/app. Default is dry run. Existing legacy
pages without a normalized snapshot are reported, not silently migrated.
Use the panel database transaction to serialize with concurrent publishing.
"""
import argparse
import os
from pathlib import Path
import sys

from backend.athlete_pages.storage import refresh_page
from backend.db import closing_db, database_path, write_transaction


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('publication_id', nargs='*')
    parser.add_argument('--apply', action='store_true')
    options = parser.parse_args()
    root = Path(os.getenv('PANEL_PUBLIC_ROOT', '/srv/ftp'))
    ids = options.publication_id or sorted(
        page.parent.relative_to(root).as_posix()
        for page in root.glob('[0-9][0-9][0-9][0-9]/*/*/athletes.html')
    )
    failures = 0
    with closing_db(database_path()) as conn:
        for publication_id in ids:
            try:
                with write_transaction(conn):
                    result = refresh_page(root, publication_id, apply=options.apply)
                print(f'{publication_id}: {result}')
            except (OSError, ValueError, KeyError) as exc:
                failures += 1
                print(f'{publication_id}: SKIPPED: {exc}', file=sys.stderr)
    print(f'Checked {len(ids)}, skipped {failures}; apply={options.apply}')
    return bool(failures)


if __name__ == '__main__':
    raise SystemExit(main())
