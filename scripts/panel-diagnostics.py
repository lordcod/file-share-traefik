#!/usr/bin/env python3
"""Read-only deployment health audit; never reads or prints credentials/hashes.

Run from the root of file-share-traefik on the VPS. Checks contract between
catalog, published files and SQLite ACL without modifying live data.
"""

import json
import sqlite3
from pathlib import Path


def main():
    root = Path('data')
    # catalog-data is a Docker named volume, supplied via --catalog.
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--database', default='private/panel-state/panel.sqlite3', type=Path)
    args = parser.parse_args()
    catalogue = json.loads(args.catalog.read_text(encoding='utf-8'))
    entries = catalogue.get('competitions', [])
    missing = []
    invalid = []
    for item in entries:
        code = item.get('id', '')
        path = root.joinpath(*str(code).split('/'), 'index.html')
        if not path.is_file():
            missing.append(code)
        if not (isinstance(code, str) and len(code.split('/')) == 3
                and isinstance(item.get('sessionDates'), list)):
            invalid.append(code)
    print('catalog_entries=', len(entries))
    print('catalog_schema=', catalogue.get('schemaVersion'))
    print('catalog_missing_index=', len(missing), missing[:10])
    print('catalog_invalid_shape=', len(invalid), invalid[:10])
    print('catalog_updated_at=', str(catalogue.get('generatedAt', ''))[:40])
    with sqlite3.connect(f'file:{args.database.resolve()}?mode=ro', uri=True) as db:
        print('users_by_role=', dict(db.execute('SELECT role, count(*) FROM users GROUP BY role').fetchall()))
        print('rules_count=', db.execute('SELECT count(*) FROM rules').fetchone()[0])
        print('audit_count=', db.execute('SELECT count(*) FROM audit').fetchone()[0])
        print('audit_denials=', db.execute('SELECT count(*) FROM audit WHERE allowed=0').fetchone()[0])
        print('audit_generated_smoke_entries=', db.execute("""
            SELECT count(*) FROM audit
            WHERE username LIKE 'smokeftps_%'
               OR path LIKE '/.swimtab-smoke-%'
               OR path LIKE '%/SWIMTAB_TEST_%'
        """).fetchone()[0])
        print('audit_generated_smoke_denials=', db.execute("""
            SELECT count(*) FROM audit
            WHERE allowed=0 AND
              (username LIKE 'smokeftps_%' OR path LIKE '/.swimtab-smoke-%'
               OR path LIKE '%/SWIMTAB_TEST_%')
        """).fetchone()[0])
        print('root_account_count=', db.execute('SELECT count(*) FROM root_account').fetchone()[0])
        print('dangling_rules=', db.execute('SELECT count(*) FROM rules r LEFT JOIN users u ON r.user_id=u.id WHERE u.id IS NULL').fetchone()[0])


if __name__ == '__main__':
    main()
