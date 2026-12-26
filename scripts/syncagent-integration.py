"""Exercise native Sync against a real temporary FastAPI and synthetic Live Info.

No real credentials, production URLs, registry modifications, or live files.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.app import create_app
from backend.tests.test_live_info import sample_resources


def main():
    publication = '2026/SWIMTAB_TEST_CONNECT/01'
    resources = sample_resources()
    resources['/entries/2'] = resources.pop('/entries/CODE-B')
    resources['/results/1'] = resources.pop('/results/9001')
    os.environ['FTP_USER'] = 'sync-e2e-local-admin'
    os.environ['FTP_PASSWORD'] = 'synthetic-only-password'
    with tempfile.TemporaryDirectory(prefix='swimtab-sync-e2e-') as name:
        root = Path(name)
        public = root / 'public'
        folder = public / publication
        folder.mkdir(parents=True)
        original = b'<!doctype html><title>Test protocol</title>'
        (folder / 'index.html').write_bytes(original)
        meet = resources['/globals']
        catalog = root / 'catalog.json'
        catalog.write_text(json.dumps({'schemaVersion': 1, 'generatedAt': '2026-12-25T00:00:00Z', 'competitions': [{
            'id': publication, 'year': 2026, 'series': 'SWIMTAB_TEST_CONNECT', 'code': '01',
            'title': meet['name'], 'url': '/' + publication + '/index.html',
            'sessionDates': [s['date'] for s in meet['sessions']], 'sourceUpdatedAtLocal': None,
        }]}, ensure_ascii=False), encoding='utf-8')
        fixture = root / 'resources.json'
        fixture.write_text(json.dumps(resources, ensure_ascii=False), encoding='utf-8')
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        app = create_app(root / 'state.sqlite3', public, catalog, secure_cookie=False, origin=base)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False))
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
                for _ in range(100):
                    if server.started:
                        break
                    time.sleep(.1)
                assert server.started, 'Fixture API did not start'
                login = client.post('/api/auth/login', json={'username': 'sync-e2e-local-admin', 'password': 'synthetic-only-password'})
                assert login.status_code == 200, 'Fixture login failed'
                client.headers['X-CSRF-Token'] = login.json()['csrf_token']
                user = client.post('/api/users', json={'username': 'sync_fixture', 'display_name': 'Sync fixture'})
                assert user.status_code == 201
                rule = client.post('/api/rules', json={
                    'user_id': user.json()['id'], 'scope_prefix': '/' + publication, 'pattern': '^/.*$',
                    'permissions': {'create': True, 'replace': True, 'mkdir': False, 'delete': False, 'rename': False}})
                assert rule.status_code == 201
                assert not (folder / 'athletes.json').exists()
                subprocess.run(['go', 'test', '-run', '^TestConnectEndToEnd$', '-count=1', '-v'], cwd=ROOT / 'syncagent', check=True, timeout=90,
                               env={**os.environ, 'SWIMTAB_E2E_API': base, 'SWIMTAB_E2E_FIXTURE': str(fixture),
                                    'SWIMTAB_E2E_PASSWORD': user.json()['password'], 'SWIMTAB_E2E_PUBLICATION': publication})
                saved = json.loads((folder / 'athletes.json').read_text(encoding='utf-8'))
                assert saved['source'] == 'live-info'
                assert any(start.get('result') == '29.87' for start in saved['snapshot']['starts']), 'Changed result not published'
                assert (folder / 'index.html').read_bytes() == original
                status = client.get('/api/athletes/status', params={'publication_id': publication}).json()
                assert status['live_bound'] and status['published'] and status['revision'] == saved['revision']
                print('End-to-end: native Go collection -> FTP account -> real FastAPI -> first and changed snapshot PASS')
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            sock.close()


if __name__ == '__main__':
    main()
