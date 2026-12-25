"""LENEX athlete pages: real parsing, preview, publication and filesystem safety."""
import base64
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.athlete_pages import build_html, parse_lenex, publication_location, write_page
from backend.athlete_pages.model import CompetitionSnapshot
from backend.athlete_pages.reviews import ReviewStore


SAMPLE = (Path(__file__).parent / 'fixtures' / 'meet.lef').read_bytes()


def sample_catalog(publication_id='2026/GNP/01'):
    year, series, code = publication_id.split('/')
    return {'schemaVersion': 1, 'generatedAt': '2026-12-25T00:00:00Z', 'competitions': [{
        'id': publication_id, 'year': int(year), 'series': series, 'code': code,
        'title': 'Кубок Водный', 'url': '/' + publication_id + '/index.html',
        'sessionDates': ['2026-12-25'], 'sourceUpdatedAtLocal': None,
    }]}


def update_synthetic_catalog_dates(root, dates):
    """Only update this test's tmp_path catalogue; never public competition data."""
    catalog_path = root.parent / 'catalog.json'
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    catalog['competitions'][0]['sessionDates'] = dates
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('FTP_USER', 'admin')
    monkeypatch.setenv('FTP_PASSWORD', 'test-only-password-from-env')
    root = tmp_path / 'data'
    folder = root / '2026' / 'GNP' / '01'
    folder.mkdir(parents=True)
    (folder / 'index.html').write_text('Original SPLASH content', encoding='utf-8')
    catalog = tmp_path / 'catalog.json'
    catalog.write_text(json.dumps(sample_catalog()), encoding='utf-8')
    db = tmp_path / 'panel.sqlite3'
    app = create_app(db, root, catalog, secure_cookie=False, origin='http://testserver')
    with TestClient(app) as client:
        response = client.post('/api/auth/login', json={'username': 'admin', 'password': 'test-only-password-from-env'})
        assert response.status_code == 200
        client.headers.update({'X-CSRF-Token': response.json()['csrf_token']})
        yield client, root, folder


def payload(content=SAMPLE, filename='meet.lef', publication_id='2026/GNP/01'):
    return {'filename': filename, 'publication_id': publication_id,
            'content_base64': base64.b64encode(content).decode('ascii')}


def embedded_data(page):
    match = re.search(r'<script type="application/json" id="swimtab-data">(.*?)</script>',
                      page, re.DOTALL)
    assert match, 'Published page must contain its serialized dataset'
    return json.loads(match.group(1))


def test_lenex_parser_keeps_heat_time_and_unknowns():
    data, summary = parse_lenex(SAMPLE, 'meet.lef')
    assert summary['name'] == 'Кубок Водный'
    assert summary['athletes'] == 2
    assert summary['events'] == 2
    assert summary['races'] == 2
    assert summary['heat_times'] == 1
    assert isinstance(data, CompetitionSnapshot)
    one, two = data.starts
    heat = next(heat for heat in data.heats if heat.id == one.heatId)
    assert (heat.num, one.lane, heat.time) == (3, 4, '09:16')
    assert (data.sessions[0].time, two.heatId, two.lane, two.status) == ('09:00', None, None, 'DNS')
    assert data.events[1].time is None
    assert len(summary['warnings']) == 2


def test_compressed_lenex():
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as archive:
        archive.writestr('meet.lef', SAMPLE)
    assert parse_lenex(buffer.getvalue(), 'swim.lxf')[1]['athletes'] == 2


def test_relay_roster_adds_starts_to_named_athletes():
    sample = (Path(__file__).parent / 'fixtures' / 'relay.lef').read_bytes()
    dataset, summary = parse_lenex(sample, 'relay.lef')
    assert summary['athletes'] == 2
    assert summary['races'] == 2
    assert summary['heat_times'] == 2
    assert len(dataset.starts) == 1
    race = dataset.starts[0]
    assert set(race.athleteIds) == {person.id for person in dataset.athletes}
    assert dataset.events[0].name.startswith('4×50 м')
    assert race.team == 'Первый состав'
    assert (dataset.heats[0].num, race.lane, dataset.heats[0].time) == (2, 2, '10:11')


def test_reject_dtd_and_invalid_data():
    with pytest.raises(ValueError, match='DTD'):
        parse_lenex(b'<!DOCTYPE LENEX [<!ENTITY x "danger">]><LENEX/>', 'a.lef')
    with pytest.raises(ValueError, match='Не удалось разобрать'):
        parse_lenex(b'<LENEX>', 'a.lef')
    with pytest.raises(ValueError, match='расширением'):
        parse_lenex(SAMPLE, 'a.pdf')
    with pytest.raises(ValueError, match='Неверный путь'):
        publication_location(Path('C:/'), '2026/../GNP')


def test_preview_publish_updates_only_athletes(prepared, monkeypatch):
    client, root, folder = prepared
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['published'] is False
    params = payload()
    result = client.post('/api/athletes/check', json=params)
    assert result.status_code == 200, result.text
    review = result.json()
    assert review['summary']['races'] == 2
    assert review['source_sha256'] == hashlib.sha256(SAMPLE).hexdigest()
    assert not (folder / 'athletes.html').exists()

    publish = {'publication_id': params['publication_id'], 'review_id': review['review_id']}
    invalid = client.post('/api/athletes/publish', json={**publish, 'review_id': '0' * 32})
    assert invalid.status_code == 409
    assert not (folder / 'athletes.html').exists()

    def no_reparse(*args):
        pytest.fail('Publishing must use the reviewed snapshot without LENEX')
    monkeypatch.setattr('backend.app.parse_lenex', no_reparse)
    publication = client.post('/api/athletes/publish', json=publish)
    assert publication.status_code == 200, publication.text
    assert publication.json()['url'] == '/2026/GNP/01/athletes.html'
    html = (folder / 'athletes.html').read_text(encoding='utf-8')
    assert embedded_data(html)['athletes'][0]['last'] == 'Соколова'
    assert embedded_data(html)['schemaVersion'] == 1
    assert 'Кубок Водный' in html
    assert 'swimtab-data' in html
    assert 'ВЫМЫШЛЕНЫ' not in html
    assert 'athletes/' not in html
    assert 'href="./style.css"' not in html
    assert 'src="./public.js"' not in html
    assert 'backend/athlete_pages' not in html
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['published'] is True

    again = client.post('/api/athletes/publish', json=publish)
    assert again.status_code == 200
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    assert not any(path.name.startswith('.athletes-') for path in folder.iterdir())
    assert {path.name for path in folder.iterdir()} == {'index.html', 'athletes.html', 'athletes.json'}
    stored = json.loads((folder / 'athletes.json').read_text(encoding='utf-8'))
    assert stored['source'] == 'lenex'
    assert stored['snapshot'] == embedded_data(html)
    assert stored['revision'] == publication.json()['revision']


def test_refresh_published_ui_preserves_source_data(prepared):
    from backend.athlete_pages.storage import refresh_page

    client, root, folder = prepared
    review = client.post('/api/athletes/check', json=payload()).json()
    assert client.post('/api/athletes/publish', json={
        'publication_id': '2026/GNP/01', 'review_id': review['review_id']}).status_code == 200
    page = folder / 'athletes.html'
    current = page.read_bytes()
    # Simulate an older renderer; never rewrite or re-parse the source export.
    legacy = current.replace(b'</body>', b'<!-- old interface --></body>')
    page.write_bytes(legacy)
    snapshot = (folder / 'athletes.json').read_bytes()
    index = (folder / 'index.html').read_bytes()
    dry_run = refresh_page(root, '2026/GNP/01')
    assert dry_run['changed'] and dry_run['source'] == 'lenex'
    assert page.read_bytes() == legacy
    assert refresh_page(root, '2026/GNP/01', apply=True) == dry_run
    assert page.read_bytes() == current
    assert not refresh_page(root, '2026/GNP/01', apply=True)['changed']
    assert (folder / 'athletes.json').read_bytes() == snapshot
    assert (folder / 'index.html').read_bytes() == index
    broken = json.loads(snapshot)
    broken['snapshot']['meet']['name'] = 'Wrong competition'
    (folder / 'athletes.json').write_text(json.dumps(broken), encoding='utf-8')
    with pytest.raises(ValueError, match='Контрольная сумма'):
        refresh_page(root, '2026/GNP/01', apply=True)
    assert page.read_bytes() == current


def test_template_escapes_all_untrusted_metadata():
    dataset, _ = parse_lenex(SAMPLE, 'meet.lef')
    dataset = dataset.model_dump(mode='json')
    attack = '</script><img src=x onerror=alert(1)>'
    dataset['meet']['name'] = attack
    dataset['meet']['city'] = '<b>city</b>'
    dataset['athletes'][0]['last'] = attack
    page = build_html(CompetitionSnapshot.model_validate(dataset), '2026/GNP/01').decode('utf-8')
    assert '<img src=x onerror=alert(1)>' not in page
    assert '<b>city</b>' not in page
    assert '&lt;b&gt;city&lt;/b&gt;' in page
    assert embedded_data(page)['athletes'][0]['last'] == attack


def test_review_is_scoped_and_expired():
    dataset, _ = parse_lenex(SAMPLE, 'meet.lef')
    reviews = ReviewStore()
    token = reviews.save('session-a', '2026/GNP/01', dataset)
    assert reviews.get(token, 'session-a', '2026/GNP/01') == dataset
    assert reviews.get(token, 'session-b', '2026/GNP/01') is None
    assert reviews.get(token, 'session-a', '2026/GNP/02') is None
    replacement = reviews.save('session-a', '2026/GNP/01', dataset)
    assert reviews.get(token, 'session-a', '2026/GNP/01') is None
    assert reviews.get(replacement, 'session-a', '2026/GNP/01') == dataset
    expired = ReviewStore(ttl=0)
    assert expired.get(expired.save('a', 'b', dataset), 'a', 'b') is None


def test_real_splash_compatibility_variants():
    # These synthetic mutations reproduce quirks observed in actual exports,
    # without committing real athlete/contact information.
    sample = SAMPLE.decode('utf-8').replace('name="МКСШОР Вода"', 'type="UNATTACHED"')
    sample = sample.replace(' birthdate="2013-04-04"', '')
    sample = sample.replace('<ENTRY eventid="1" heatid="2" lane="4" />',
                            '<ENTRY eventid="1" heatid="2" lane="0" status="DNS" />')
    sample = sample.replace('<ATHLETES>', '<CONTACT city="Казань"/><ATHLETES>')
    sample = sample.replace('<SESSIONS>', '<FACILITY/><POINTTABLE/><SESSIONS>')
    dataset, summary = parse_lenex(sample.encode('utf-8'), 'meet.lef')
    assert dataset.clubs[0].name == ''
    assert dataset.athletes[0].year is None
    assert dataset.starts[0].status == 'DNS'
    assert dataset.starts[0].lane == 0
    assert summary['results'] == 2
    assert any('год рождения' in warning for warning in summary['warnings'])


def test_missing_names_in_splash_entries():
    sample = SAMPLE.decode('utf-8').replace(' firstname="Арина"', '')
    sample = sample.replace(' lastname="Иванов"', ' lastname=""')
    dataset, summary = parse_lenex(sample.encode('utf-8'), 'entries.lef')
    assert [(a.first, a.last) for a in dataset.athletes] == [('', 'Соколова'), ('Павел', '')]
    assert len(dataset.starts) == 2
    assert 'Неполное имя спортсмена: 2' in summary['warnings']
    assert '__SWIMTAB_MISSING__' not in build_html(dataset, '2026/GNP/01').decode('utf-8')


def test_multiple_results_same_event_not_overwritten():
    extra = '<RESULT resultid="2" eventid="2" swimtime="00:01:06.99" />'
    sample = SAMPLE.decode('utf-8').replace('</RESULTS>', extra + '</RESULTS>')
    dataset, _ = parse_lenex(sample.encode('utf-8'), 'meet.lef')
    assert {start.resultId for start in dataset.starts if start.resultId} == {'1', '2'}
    assert any(start.result == '1:06.99' for start in dataset.starts)


def test_incompatible_date_rejected(prepared):
    client, _, folder = prepared
    sample = SAMPLE.replace(b'2026-12-25', b'2026-12-26')
    response = client.post('/api/athletes/check', json=payload(content=sample))
    assert response.status_code == 422
    assert not (folder / 'athletes.html').exists()


def test_production_renderer_does_not_consume_design_mockups():
    dataset, _ = parse_lenex(SAMPLE, 'meet.lef')
    page = build_html(dataset, '2026/GNP/01').decode('utf-8')
    assert '<style>' in page and 'Golos+Text' in page
    assert '"swimtab-data"' in page
    assert 'МАКЕТ ДИЗАЙНА' not in page
    assert 'ДАННЫЕ ВЫМЫШЛЕНЫ' not in page
    assert 'sample.js' not in page
    assert 'Как создаётся страница' not in page


def test_unknown_publication_rejected(prepared):
    client, root, folder = prepared
    response = client.post('/api/athletes/check', json=payload(publication_id='2026/GNP/02'))
    assert response.status_code == 404
    assert not (root / '2026/GNP/02').exists()


def test_unauthed_and_missing_csrf(prepared):
    client, _, _ = prepared
    client.headers.pop('X-CSRF-Token')
    assert client.post('/api/athletes/check', json=payload()).status_code == 403
    client.cookies.clear()
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').status_code == 401


def test_live_connect_preview_and_atomic_claim(prepared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from backend.db import closing_db

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    status_url = '/api/athletes/status?publication_id=2026/GNP/01'
    existing = client.post('/api/athletes/live/token',
                           json={**target, 'expected_name': 'Название в Meet Manager'}).json()
    before = client.get(status_url).json()
    issued = client.post(base, json=target)
    assert issued.status_code == 200
    assert issued.headers['cache-control'] == 'no-store'
    ticket = issued.json()['ticket']
    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', ticket)
    metadata = {**target, 'expected_name': existing['expected_name'], 'live_connected': True}
    assert issued.json() == {**metadata, 'ticket': ticket}
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        row = dict(conn.execute('SELECT * FROM athlete_live_connect_tickets').fetchone())
        assert row['ticket_hash'] == hashlib.sha256(ticket.encode()).hexdigest()
        assert ticket not in row.values()
        assert row['previewed_at'] is None
        assert conn.execute('SELECT token_hash FROM athlete_live_tokens').fetchone()[0] == hashlib.sha256(existing['token'].encode()).hexdigest()
    with TestClient(client.app) as anonymous:
        assert anonymous.post(base, json=target).status_code == 401
        assert anonymous.post(base + '/claim', json={'ticket': ticket}).status_code == 409, 'Preview is mandatory'
        for _ in range(2):
            preview = anonymous.post(base + '/preview', json={'ticket': ticket})
            assert preview.status_code == 200
            assert preview.json() == {**metadata, 'reusable': False}
            assert preview.headers['cache-control'] == 'no-store'
        reusable = anonymous.post(base + '/preview',
                                  json={'ticket': ticket, 'current_token': existing['token']})
        assert reusable.status_code == 200
        assert reusable.json() == {**metadata, 'reusable': True}
        assert anonymous.post(base + '/claim', json={'ticket': ticket}).status_code == 409
        assert anonymous.post(base + '/claim',
                              json={'ticket': ticket, 'current_token': 'x' * 43}).status_code == 409
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert conn.execute('SELECT previewed_at FROM athlete_live_connect_tickets').fetchone()[0] is not None
        assert conn.execute('SELECT token_hash FROM athlete_live_tokens').fetchone()[0] == hashlib.sha256(existing['token'].encode()).hexdigest()
    assert client.get(status_url).json() == before
    old_auth = {'Authorization': 'Bearer ' + existing['token']}
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=old_auth).status_code == 409

    # Independent requests with no panel session compete for the same ticket.
    barrier = Barrier(2)
    def claim():
        anonymous = TestClient(client.app)
        try:
            barrier.wait(timeout=10)
            return anonymous.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True})
        finally:
            anonymous.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: claim(), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 410]
    successful = next(response for response in responses if response.status_code == 200)
    token = successful.json()['token']
    assert successful.json() == {**target, 'expected_name': existing['expected_name'], 'token': token,
                                 'reused': False}
    assert successful.headers['cache-control'] == 'no-store'
    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', token)
    assert token not in {ticket, existing['token']}
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=old_auth).status_code == 401
    assert client.post('/api/athletes/live/heartbeat', json=target,
                       headers={'Authorization': 'Bearer ' + token}).status_code == 409
    for action in ('preview', 'claim'):
        replay = client.post(base + '/' + action, json={'ticket': ticket})
        assert replay.status_code == 410
        assert ticket not in replay.text and token not in replay.text
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert conn.execute('SELECT count(*) FROM athlete_live_connect_tickets').fetchone()[0] == 0
        assert conn.execute('SELECT token_hash FROM athlete_live_tokens').fetchone()[0] == hashlib.sha256(token.encode()).hexdigest()
        audit_text = str([tuple(row) for row in conn.execute('SELECT * FROM audit')])
        assert all(secret not in audit_text for secret in (ticket, token, existing['token']))
    assert not (folder / 'athletes.json').exists()


def test_live_connect_expiry_supersession_and_revocation(prepared, monkeypatch):
    client, root, _ = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    status_url = '/api/athletes/status?publication_id=2026/GNP/01'
    csrf = client.headers.pop('X-CSRF-Token')
    assert client.post(base, json=target).status_code == 403
    client.headers['X-CSRF-Token'] = csrf
    assert client.post(base, json={'publication_id': '2026/GNP/02'}).status_code == 404
    assert client.post(base, json={**target, 'expected_name': '   '}).status_code == 422
    assert client.post(base + '/claim', json={'ticket': 'not-valid'}).status_code == 422

    def issue(**extra):
        response = client.post(base, json={**target, **extra})
        assert response.status_code == 200
        return response.json()

    def assert_invalid(ticket):
        for action in ('preview', 'claim'):
            response = client.post(base + '/' + action, json={'ticket': ticket})
            assert response.status_code == 410
            assert ticket not in response.text

    initial = issue()
    assert initial['expected_name'] == 'Кубок Водный'
    assert not initial['live_connected']
    assert not client.get(status_url).json()['live_connected']
    latest = issue(expected_name='Ручное название')
    assert latest['expected_name'] == 'Ручное название'
    assert_invalid(initial['ticket'])
    monkeypatch.setattr('backend.app.LIVE_CONNECT_SECONDS', 0)
    expired = issue()['ticket']
    assert_invalid(expired)
    assert not client.get(status_url).json()['live_connected']
    monkeypatch.setattr('backend.app.LIVE_CONNECT_SECONDS', 180)

    ticket = issue()['ticket']
    assert client.post('/api/athletes/live/revoke', json=target).status_code == 200
    assert_invalid(ticket)
    ticket = issue()['ticket']
    assert client.post('/api/athletes/live/token', json={**target, 'expected_name': 'Новое название'}).status_code == 200
    assert_invalid(ticket)
    ticket = issue()['ticket']
    review = client.post('/api/athletes/check', json=payload()).json()
    assert client.post('/api/athletes/publish', json={**target, 'review_id': review['review_id']}).status_code == 200
    # LENEX is an equal source: it must never revoke an unrelated Live Info
    # ticket (manual revoke, rotation and session logout still do).
    kept = client.post(base + '/preview', json={'ticket': ticket})
    assert kept.status_code == 200
    assert kept.json()['live_connected']
    assert client.post(base + '/claim', json={'ticket': ticket}).status_code == 409
    ticket = issue()['ticket']
    assert client.post('/api/auth/logout').status_code == 200
    assert_invalid(ticket)


def test_live_connect_reuse_preserves_active_key_and_bound_identity(prepared):
    from backend.db import closing_db, write_transaction

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    original = client.post('/api/athletes/live/token',
                           json={**target, 'expected_name': 'Кубок Водный'}).json()['token']
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute('''UPDATE athlete_live_tokens
            SET identity_hash='verified-local-source',last_seen_at='2026-12-25T18:00:00Z'
            WHERE publication_id=?''', (target['publication_id'],))
    before = client.get('/api/athletes/status?publication_id=2026/GNP/01').json()
    issued = client.post(base, json=target).json()
    with TestClient(client.app) as sync:
        # A wrong key must neither be reported reusable nor expose the real key.
        wrong = sync.post(base + '/preview',
                          json={'ticket': issued['ticket'], 'current_token': 'x' * 43})
        assert wrong.json()['reusable'] is False
        assert original not in wrong.text
        ok = sync.post(base + '/preview',
                       json={'ticket': issued['ticket'], 'current_token': original})
        assert ok.json() == {**target, 'expected_name': 'Кубок Водный',
                             'live_connected': True, 'reusable': True}
        claimed = sync.post(base + '/claim',
                            json={'ticket': issued['ticket'], 'current_token': original})
        assert claimed.status_code == 200
        assert claimed.json() == {**target, 'expected_name': 'Кубок Водный',
                                  'token': original, 'reused': True}
        assert claimed.headers['cache-control'] == 'no-store'
        assert sync.post(base + '/claim',
                         json={'ticket': issued['ticket'], 'current_token': original}).status_code == 410
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json() == before
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        saved = conn.execute('''SELECT token_hash,identity_hash,last_seen_at FROM athlete_live_tokens
            WHERE publication_id=?''', (target['publication_id'],)).fetchone()
        assert tuple(saved) == (hashlib.sha256(original.encode()).hexdigest(),
                                'verified-local-source', '2026-12-25T18:00:00Z')
        assert not conn.execute('SELECT 1 FROM athlete_live_connect_tickets').fetchone()
        audit_text = repr([tuple(row) for row in conn.execute('SELECT * FROM audit')])
        assert original not in audit_text and issued['ticket'] not in audit_text
    assert not (folder / 'athletes.json').exists()


def test_live_connect_first_claim_does_not_need_replace_confirmation(prepared):
    from backend.db import closing_db

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    issued = client.post(base, json=target)
    assert issued.status_code == 200 and not issued.json()['live_connected']
    ticket = issued.json()['ticket']
    with TestClient(client.app) as sync:
        assert sync.post(base + '/claim', json={'ticket': ticket}).status_code == 409
        preview = sync.post(base + '/preview', json={'ticket': ticket})
        assert preview.json() == {**target, 'expected_name': 'Кубок Водный',
                                  'live_connected': False, 'reusable': False}
        claimed = sync.post(base + '/claim', json={'ticket': ticket})
        assert claimed.status_code == 200
        token = claimed.json()['token']
        assert claimed.json() == {**target, 'expected_name': 'Кубок Водный',
                                  'token': token, 'reused': False}
        assert claimed.headers['cache-control'] == 'no-store'
        assert sync.post(base + '/claim', json={'ticket': ticket}).status_code == 410
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert conn.execute('SELECT token_hash FROM athlete_live_tokens').fetchone()[0] == hashlib.sha256(token.encode()).hexdigest()
        assert token not in repr([tuple(row) for row in conn.execute('SELECT * FROM audit')])
    assert client.post('/api/athletes/live/heartbeat', json=target,
                       headers={'Authorization': 'Bearer ' + token}).status_code == 409
    assert not (folder / 'athletes.json').exists()


def test_lenex_publication_retains_live_token_bound_identity_and_pending_ticket(prepared):
    """LENEX never revokes Live Info, even during an existing pairing preview."""
    from backend.db import closing_db
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    resources = sample_resources()
    for session in resources['/globals']['sessions'] + resources['/events/bysession']['sessions']:
        session['date'] = '2026-12-25'
    token = client.post('/api/athletes/live/token',
                        json={**target, 'expected_name': resources['/globals']['name']}).json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    live = client.post('/api/athletes/live/sync', json={**target, 'resources': resources}, headers=auth)
    assert live.status_code == 200, live.text
    current = client.post('/api/athletes/live/connect', json=target).json()
    ticket = current['ticket']
    with TestClient(client.app) as agent:
        assert agent.post('/api/athletes/live/connect/preview',
                          json={'ticket': ticket, 'current_token': token}).json()['reusable']
        with closing_db(root.parent / 'panel.sqlite3') as conn:
            before = tuple(conn.execute('''SELECT token_hash,expected_name,identity_hash,
                identity_number,identity_dates,created_at,last_seen_at FROM athlete_live_tokens''').fetchone())
            pending = tuple(conn.execute('''SELECT publication_id,ticket_hash,session_hash,
                expected_name,expires_at,previewed_at,previewed_token_hash,
                previewed_live_name FROM athlete_live_connect_tickets''').fetchone())
        checked = client.post('/api/athletes/check', json=payload()).json()
        replaced = client.post('/api/athletes/publish', json={**target, 'review_id': checked['review_id']})
        assert replaced.status_code == 200, replaced.text
        assert json.loads((folder / 'athletes.json').read_bytes())['source'] == 'lenex'
        with closing_db(root.parent / 'panel.sqlite3') as conn:
            after = tuple(conn.execute('''SELECT token_hash,expected_name,identity_hash,
                identity_number,identity_dates,created_at,last_seen_at FROM athlete_live_tokens''').fetchone())
            after_pending = tuple(conn.execute('''SELECT publication_id,ticket_hash,session_hash,
                expected_name,expires_at,previewed_at,previewed_token_hash,
                previewed_live_name FROM athlete_live_connect_tickets''').fetchone())
        assert after == before
        assert after_pending == pending
        reused = agent.post('/api/athletes/live/connect/claim',
                            json={'ticket': ticket, 'current_token': token})
        assert reused.status_code == 200, reused.text
        assert reused.json()['token'] == token and reused.json()['reused']
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['live_bound']
    live_again = client.post('/api/athletes/live/sync', json={**target, 'resources': resources}, headers=auth)
    assert live_again.status_code == 200, live_again.text
    assert json.loads((folder / 'athletes.json').read_bytes())['source'] == 'live-info'
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_global_system_key_admin_csrf_hash_only_rotation_and_revocation(prepared):
    """System settings are the only place to issue or revoke the shared key."""
    from backend.db import closing_db, write_transaction

    client, root, folder = prepared
    api = '/api/athletes/live/system-key'
    check = '/api/athletes/live/key/check'
    with TestClient(client.app) as anonymous:
        assert anonymous.get(api).status_code == 401
        assert anonymous.post(api).status_code == 401
        assert anonymous.delete(api).status_code == 401
        assert anonymous.post(check).status_code == 401
    assert client.get(api).json() == {'configured': False}
    assert client.get(api + '?token=plaintext-in-url').status_code == 400
    assert client.post(api, headers={'X-CSRF-Token': ''}).status_code == 403
    assert client.delete(api, headers={'X-CSRF-Token': ''}).status_code == 403
    assert client.post(api, headers={'Origin': 'https://other.invalid'}).status_code == 403
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute("UPDATE users SET role='viewer' WHERE username='admin'")
    assert client.get(api).status_code == 403
    assert client.post(api).status_code == 403
    assert client.delete(api).status_code == 403
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute("UPDATE users SET role='admin' WHERE username='admin'")
    assert client.post(api + '?token=plaintext-in-url').status_code == 400
    issued = client.post(api)
    assert issued.status_code == 200 and issued.headers['cache-control'] == 'no-store'
    secret = issued.json()['token']
    assert re.fullmatch(r'[A-Za-z0-9_-]{43}', secret)
    assert issued.json() == {'token': secret, 'configured': True}
    assert client.get(api).json() == {'configured': True}
    assert secret not in client.get(api).text
    auth = {'Authorization': 'Bearer ' + secret}
    with TestClient(client.app) as agent:
        assert agent.post(check, headers=auth).json() == {'valid': True, 'scope': 'global'}
        assert agent.post(check, headers=auth).headers['cache-control'] == 'no-store'
        assert agent.post(check + '?token=secret', headers=auth).status_code == 400
        assert agent.post(check, headers={'Authorization': 'Bearer invalid'}).status_code == 401
        assert agent.post(check, headers={'Authorization': 'Bearer ' + 'x' * 43}).status_code == 401
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        row = conn.execute('SELECT * FROM athlete_live_system_key').fetchone()
        assert row['singleton'] == 1
        assert row['token_hash'] == hashlib.sha256(secret.encode()).hexdigest()
        assert secret not in repr([tuple(r) for r in conn.execute('SELECT * FROM audit')])
        assert conn.execute('SELECT count(*) FROM athlete_live_tokens').fetchone()[0] == 0
    newer = client.post(api)
    assert newer.status_code == 200
    secret2 = newer.json()['token']
    assert secret2 != secret
    with TestClient(client.app) as agent:
        assert agent.post(check, headers=auth).status_code == 401
        assert agent.post(check, headers={'Authorization': 'Bearer ' + secret2}).status_code == 200
    assert client.delete(api + '?token=secret').status_code == 400
    assert client.delete(api).json() == {'configured': False}
    assert client.get(api).json() == {'configured': False}
    assert client.delete(api).json() == {'configured': False}
    with TestClient(client.app) as agent:
        assert agent.post(check, headers={'Authorization': 'Bearer ' + secret2}).status_code == 401
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert not conn.execute('SELECT 1 FROM athlete_live_system_key').fetchone()
        audit_text = repr([tuple(row) for row in conn.execute('SELECT * FROM audit')])
        assert secret not in audit_text and secret2 not in audit_text
    assert not (folder / 'athletes.json').exists()


def test_global_system_key_never_elevates_legacy_publication_key_or_ticket(prepared):
    """Rotating/revoking a system key never modifies older per-meet credentials."""
    from backend.db import closing_db
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    resources = sample_resources()
    for session in resources['/globals']['sessions'] + resources['/events/bysession']['sessions']:
        session['date'] = '2026-12-25'
    legacy = client.post('/api/athletes/live/token',
                         json={**target, 'expected_name': resources['/globals']['name']}).json()['token']
    issued_ticket = client.post('/api/athletes/live/connect', json=target).json()['ticket']
    with TestClient(client.app) as agent:
        assert agent.post('/api/athletes/live/connect/preview',
                          json={'ticket': issued_ticket, 'current_token': legacy}).json()['reusable']
        assert agent.post('/api/athletes/live/key/check',
                          headers={'Authorization': 'Bearer ' + legacy}).status_code == 401
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        old_row = tuple(conn.execute('SELECT * FROM athlete_live_tokens').fetchone())
        old_ticket = tuple(conn.execute('SELECT * FROM athlete_live_connect_tickets').fetchone())
    shared = client.post('/api/athletes/live/system-key').json()['token']
    assert client.post('/api/athletes/live/key/check',
                       headers={'Authorization': 'Bearer ' + shared}).status_code == 200
    newer = client.post('/api/athletes/live/system-key').json()['token']
    assert newer != shared
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert tuple(conn.execute('SELECT * FROM athlete_live_tokens').fetchone()) == old_row
        assert tuple(conn.execute('SELECT * FROM athlete_live_connect_tickets').fetchone()) == old_ticket
    with TestClient(client.app) as agent:
        claimed = agent.post('/api/athletes/live/connect/claim',
                             json={'ticket': issued_ticket, 'current_token': legacy})
        assert claimed.status_code == 200
        assert claimed.json()['token'] == legacy and claimed.json()['reused']
    assert client.delete('/api/athletes/live/system-key').json()['configured'] is False
    assert client.post('/api/athletes/live/key/check',
                       headers={'Authorization': 'Bearer ' + newer}).status_code == 401
    still_legacy = client.post('/api/athletes/live/sync',
                               json={**target, 'resources': resources},
                               headers={'Authorization': 'Bearer ' + legacy})
    assert still_legacy.status_code == 200, still_legacy.text
    assert json.loads((folder / 'athletes.json').read_bytes())['source'] == 'live-info'
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['live_bound']


def test_global_sync_two_catalog_meets_independent_bindings_lenex_and_rotation(prepared):
    """One manual key syncs two meets; LENEX/rotation cannot reset identity."""
    from backend.db import closing_db
    from backend.tests.test_live_info import sample_resources

    client, root, first_folder = prepared
    catalog_path = root.parent / 'catalog.json'
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    first = catalog['competitions'][0]
    first.update(title='Проверочный старт',
                 sessionDates=['2026-12-25', '2026-12-27', '2026-12-28'])
    second = {**first, 'id': '2026/GNP/02', 'code': '02',
              'title': 'Другое соревнование',
              'sessionDates': ['2026-12-29', '2026-12-30'],
              'url': '/2026/GNP/02/index.html'}
    catalog['competitions'].append(second)
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    second_folder = root / '2026' / 'GNP' / '02'
    second_folder.mkdir(parents=True)
    (second_folder / 'index.html').write_text('Another original meet', encoding='utf-8')
    target_a, target_b = {'publication_id': first['id']}, {'publication_id': second['id']}
    resources_a = sample_resources()
    resources_b = json.loads(json.dumps(resources_a))
    resources_b['/globals']['name'] = '   ДРУГОЕ    СОРЕВНОВАНИЕ '
    resources_b['/globals']['city'] = 'Другой город'
    for i, day in enumerate(('2026-12-29', '2026-12-30')):
        resources_b['/globals']['sessions'][i]['date'] = day
        resources_b['/events/bysession']['sessions'][i]['date'] = day
    token = client.post('/api/athletes/live/system-key').json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    sync_url = '/api/athletes/live/sync'
    heartbeat = '/api/athletes/live/heartbeat'

    assert client.post(heartbeat, json=target_a, headers=auth).status_code == 409
    assert client.post(sync_url, json={**target_a, 'resources': resources_a}, headers=auth).status_code == 200
    assert client.post(sync_url, json={**target_b, 'resources': resources_b}, headers=auth).status_code == 200
    a_before = (first_folder / 'athletes.json').read_bytes()
    b_before = (second_folder / 'athletes.json').read_bytes()
    assert json.loads(a_before)['snapshot']['meet']['name'] == 'Проверочный старт'
    assert json.loads(b_before)['snapshot']['meet']['name'].strip().casefold() == 'другое    соревнование'
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert conn.execute('SELECT count(*) FROM athlete_live_system_bindings').fetchone()[0] == 2
        assert conn.execute('SELECT count(*) FROM athlete_live_tokens').fetchone()[0] == 0
        bound_before = tuple(conn.execute('''SELECT identity_hash,identity_number,identity_dates,created_at
            FROM athlete_live_system_bindings WHERE publication_id=?''', (target_a['publication_id'],)).fetchone())
    admin_status = client.get('/api/athletes/status?publication_id=2026/GNP/01').json()
    assert admin_status['live_connected'] and admin_status['live_bound']
    assert admin_status['live_expected_name'] == 'Проверочный старт'
    assert client.post(heartbeat, json=target_a, headers=auth).json()['published']
    assert client.post(heartbeat, json=target_b, headers=auth).json()['published']
    assert client.post(heartbeat + '?token=secret-in-url', json=target_a,
                       headers=auth).status_code == 400
    assert client.post(sync_url + '?token=secret-in-url',
                       json={**target_a, 'resources': resources_a}, headers=auth).status_code == 400

    # A globally scoped token is not authorized to send a different meet to
    # a catalog path, even if its own date and year happen to fit.
    assert client.post(sync_url, json={**target_a, 'resources': resources_b}, headers=auth).status_code == 409
    assert client.post(sync_url, json={**target_b, 'resources': resources_a}, headers=auth).status_code == 409
    other_date = json.loads(json.dumps(resources_b))
    other_date['/globals']['sessions'][0]['date'] = '2026-12-27'
    other_date['/globals']['sessions'][1]['date'] = '2026-12-28'
    other_date['/events/bysession']['sessions'][0]['date'] = '2026-12-27'
    other_date['/events/bysession']['sessions'][1]['date'] = '2026-12-28'
    assert client.post(sync_url, json={**target_b, 'resources': other_date}, headers=auth).status_code == 422
    assert client.post(sync_url, json={'publication_id': '2026/GNP/99',
                                       'resources': resources_a}, headers=auth).status_code == 404
    assert (first_folder / 'athletes.json').read_bytes() == a_before
    assert (second_folder / 'athletes.json').read_bytes() == b_before
    # A heartbeat must also stop if the catalog title or dates change since
    # the last full verified snapshot, even though no resources are supplied.
    first_title = first['title']
    first['title'] = 'Переименованное соревнование'
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    assert client.post(heartbeat, json=target_a, headers=auth).status_code == 409
    first['title'] = first_title
    first_dates = first['sessionDates']
    first['sessionDates'] = ['2026-12-25']
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    assert client.post(heartbeat, json=target_a, headers=auth).status_code == 409
    first['sessionDates'] = first_dates
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    assert client.post(heartbeat, json=target_a, headers=auth).status_code == 200

    # LENEX can take over the published snapshot, but must not invalidate
    # either the global key or a previously bound publication.
    reviewed = client.post('/api/athletes/check', json=payload()).json()
    assert client.post('/api/athletes/publish',
                       json={**target_a, 'review_id': reviewed['review_id']}).status_code == 200
    assert json.loads((first_folder / 'athletes.json').read_bytes())['source'] == 'lenex'
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert tuple(conn.execute('''SELECT identity_hash,identity_number,identity_dates,created_at
            FROM athlete_live_system_bindings WHERE publication_id=?''', (target_a['publication_id'],)).fetchone()) == bound_before
    assert client.post('/api/athletes/live/key/check', headers=auth).status_code == 200
    resumed = client.post(sync_url, json={**target_a, 'resources': resources_a}, headers=auth)
    assert resumed.status_code == 200, resumed.text
    assert json.loads((first_folder / 'athletes.json').read_bytes())['source'] == 'live-info'

    # Manual rotation invalidates old shared credentials, but preserves
    # independent meet identities. No new per-meet key is minted.
    fresh_key = client.post('/api/athletes/live/system-key').json()['token']
    fresh_auth = {'Authorization': 'Bearer ' + fresh_key}
    assert client.post('/api/athletes/live/key/check', headers=auth).status_code == 401
    assert client.post(sync_url, json={**target_a, 'resources': resources_a}, headers=auth).status_code == 401
    assert client.post(heartbeat, json=target_a, headers=fresh_auth).status_code == 200
    assert client.post(heartbeat, json=target_b, headers=fresh_auth).status_code == 200
    # This fixture repeats one athlete result in several age groups. Update
    # all observations so consensus can confidently publish the new time.
    for group in resources_a['/results/9001']['agegroups']:
        for result in group['results']:
            result['swimtime'] = '29.89'
    changed = client.post(sync_url, json={**target_a, 'resources': resources_a}, headers=fresh_auth)
    assert changed.status_code == 200 and changed.json()['changed']
    assert any(s['result'] == '29.89' for s in json.loads(
        (first_folder / 'athletes.json').read_bytes())['snapshot']['starts'])
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert conn.execute('SELECT count(*) FROM athlete_live_tokens').fetchone()[0] == 0
        assert tuple(conn.execute('''SELECT identity_hash,identity_number,identity_dates,created_at
            FROM athlete_live_system_bindings WHERE publication_id=?''', (target_a['publication_id'],)).fetchone()) == bound_before
    assert client.delete('/api/athletes/live/system-key').status_code == 200
    assert client.post(heartbeat, json=target_a, headers=fresh_auth).status_code == 401
    assert client.post(sync_url, json={**target_b, 'resources': resources_b}, headers=fresh_auth).status_code == 401
    assert (first_folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    assert (second_folder / 'index.html').read_text(encoding='utf-8') == 'Another original meet'


def test_live_connect_end_to_end_synthetic_sync_reuse_and_refresh(prepared):
    """A real local API/database/filesystem round trip; never uses live competition data."""
    from backend.db import closing_db
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    status_url = '/api/athletes/status?publication_id=2026/GNP/01'
    sync_url = '/api/athletes/live/sync'

    # Keep the real-shaped synthetic Live Info fixture's two session dates,
    # using only the tmp_path catalog belonging to this particular test.
    catalog_path = root.parent / 'catalog.json'
    catalog = json.loads(catalog_path.read_text(encoding='utf-8'))
    catalog['competitions'][0]['sessionDates'] = ['2026-12-27', '2026-12-28']
    catalog_path.write_text(json.dumps(catalog), encoding='utf-8')
    resources = sample_resources()
    resources['/athletes'][0]['license'] = 'SYNTHETIC_PRIVATE_LICENSE'
    assert not client.get(status_url).json()['live_connected']
    assert not (folder / 'athletes.json').exists()

    # 1. Admin requests a short-lived ticket; a separate, unauthenticated
    # local agent previews and claims it only after the preview succeeds.
    issue = client.post(base, json={**target, 'expected_name': '  ПРОВЕРОЧНЫЙ   СТАРТ  '})
    assert issue.status_code == 200 and issue.headers['cache-control'] == 'no-store'
    ticket = issue.json()['ticket']
    assert issue.json()['live_connected'] is False
    assert issue.json()['expected_name'] == 'ПРОВЕРОЧНЫЙ   СТАРТ'
    with TestClient(client.app) as agent:
        preview = agent.post(base + '/preview', json={'ticket': ticket})
        assert preview.status_code == 200
        assert preview.json() == {**target, 'expected_name': 'ПРОВЕРОЧНЫЙ   СТАРТ',
                                  'live_connected': False, 'reusable': False}
        claim = agent.post(base + '/claim', json={'ticket': ticket})
        assert claim.status_code == 200 and claim.headers['cache-control'] == 'no-store'
        token = claim.json()['token']
        assert re.fullmatch(r'[A-Za-z0-9_-]{43}', token)
        assert claim.json() == {**target, 'expected_name': 'ПРОВЕРОЧНЫЙ   СТАРТ',
                                'reused': False, 'token': token}
        assert agent.post(base + '/claim', json={'ticket': ticket}).status_code == 410

    # 2. First valid, synthetic full send publishes the public JSON and binds
    # the source identity. Normalization allows different case/whitespace.
    auth = {'Authorization': 'Bearer ' + token}
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=auth).status_code == 409
    first = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert first.status_code == 200, first.text
    assert first.json()['published'] and first.json()['changed']
    json_path = folder / 'athletes.json'
    html_path = folder / 'athletes.html'
    first_json_bytes = json_path.read_bytes()
    first_html_bytes = html_path.read_bytes()
    first_public = json.loads(first_json_bytes)
    assert first_public['revision'] == first.json()['revision']
    assert first_public['source'] == 'live-info'
    assert first_public['snapshot']['meet']['name'] == 'Проверочный старт'
    assert len(first_public['snapshot']['starts']) == 2
    assert any(start['result'] == '30.03' for start in first_public['snapshot']['starts'])
    assert b'SYNTHETIC_PRIVATE_LICENSE' not in first_json_bytes
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    bound_status = client.get(status_url).json()
    assert bound_status['live_connected'] and bound_status['live_bound']
    assert bound_status['source'] == 'live-info'
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        before_reuse = tuple(conn.execute('''SELECT token_hash,expected_name,identity_hash,
            created_at,last_seen_at FROM athlete_live_tokens WHERE publication_id=?''',
                                          (target['publication_id'],)).fetchone())
    assert before_reuse[0] == hashlib.sha256(token.encode()).hexdigest()
    assert before_reuse[2] and before_reuse[4]

    # 3. Case/whitespace variants must compare with the same normalized name
    # as /live/sync: reuse the existing key without resetting identity or
    # last successful heartbeat, nor rewriting the public snapshot.
    reissue = client.post(base, json={**target, 'expected_name': 'проверочный старт'})
    assert reissue.status_code == 200 and reissue.json()['live_connected']
    reuse_ticket = reissue.json()['ticket']
    with TestClient(client.app) as agent:
        preview = agent.post(base + '/preview', json={'ticket': reuse_ticket,
                                                       'current_token': token})
        assert preview.status_code == 200
        assert preview.json() == {**target, 'expected_name': 'проверочный старт',
                                  'live_connected': True, 'reusable': True}
        reused = agent.post(base + '/claim', json={'ticket': reuse_ticket, 'current_token': token})
        assert reused.status_code == 200 and reused.headers['cache-control'] == 'no-store'
        assert reused.json() == {**target, 'expected_name': 'проверочный старт',
                                 'reused': True, 'token': token}
        assert agent.post(base + '/claim',
                          json={'ticket': reuse_ticket, 'current_token': token}).status_code == 410
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        after_reuse = tuple(conn.execute('''SELECT token_hash,expected_name,identity_hash,
            created_at,last_seen_at FROM athlete_live_tokens WHERE publication_id=?''',
                                         (target['publication_id'],)).fetchone())
    assert after_reuse == before_reuse
    assert client.get(status_url).json() == bound_status
    assert json_path.read_bytes() == first_json_bytes
    assert html_path.read_bytes() == first_html_bytes

    # 4. A changed result in the SAME synthetic source updates JSON only.
    # The original connected token is still authorized after reuse.
    for agegroup in resources['/results/9001']['agegroups']:
        for result in agegroup['results']:
            result['swimtime'] = '29.87'
    updated = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert updated.status_code == 200, updated.text
    assert updated.json()['changed'] and updated.json()['revision'] != first.json()['revision']
    new_public = json.loads(json_path.read_bytes())
    assert new_public['revision'] == updated.json()['revision']
    assert new_public['source'] == 'live-info'
    assert any(start['result'] == '29.87' for start in new_public['snapshot']['starts'])
    assert json_path.read_bytes() != first_json_bytes
    assert html_path.read_bytes() == first_html_bytes
    assert client.get(status_url).json()['live_bound']
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=auth).status_code == 200
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert tuple(conn.execute('''SELECT token_hash,identity_hash FROM athlete_live_tokens
            WHERE publication_id=?''', (target['publication_id'],)).fetchone()) == (
                before_reuse[0], before_reuse[2])
        audit_text = repr([tuple(row) for row in conn.execute('SELECT * FROM audit')])
        assert all(secret not in audit_text for secret in (ticket, reuse_ticket, token))
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_live_general_identity_allows_session_and_programme_changes(prepared):
    """Sessions, first date, programme and heats do not define meet identity."""
    from backend.app import live_identity
    from backend.db import closing_db
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    update_synthetic_catalog_dates(root, [
        '2026-12-27', '2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31'])
    resources = sample_resources()
    resources['/globals']['number'] = '42'
    target = {'publication_id': '2026/GNP/01'}
    token = client.post('/api/athletes/live/token',
                        json={**target, 'expected_name': resources['/globals']['name']}).json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    sync_url = '/api/athletes/live/sync'
    first = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert first.status_code == 200, first.text
    original_identity = live_identity(resources)
    assert original_identity.startswith('v2:')
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        bound = conn.execute('''SELECT identity_hash,identity_number,identity_dates
            FROM athlete_live_tokens WHERE publication_id=?''', (target['publication_id'],)).fetchone()
        assert tuple(bound) == (original_identity, '42', json.dumps(['2026-12-27', '2026-12-28']))

    # Realistic programme edit: first session ID and date, programme number,
    # heat ID and result's heat reference all change simultaneously.
    resources['/globals']['sessions'][0]['date'] = '2026-12-29'
    resources['/events/bysession']['sessions'][0].update(id='888', date='2026-12-29')
    resources['/events']['9001']['number'] = 68
    resources['/entries/68'] = resources.pop('/entries/1')
    resources['/events']['9001']['heats'][0]['id'] = '555'
    resources['/events/bysession']['sessions'][0]['events'][0]['heats'][0]['id'] = '555'
    heat = resources.pop('/heats/byid/101')
    heat['id'] = '555'
    resources['/heats/byid/555'] = heat
    for group in resources['/results/9001']['agegroups']:
        for result in group['results']:
            result['heatid'] = '555'
    assert live_identity(resources) == original_identity
    changed = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert changed.status_code == 200, changed.text
    assert changed.json()['changed'] and changed.json()['revision'] != first.json()['revision']
    public = json.loads((folder / 'athletes.json').read_bytes())['snapshot']
    assert any(session['id'] == '888' for session in public['sessions'])
    assert any(event['num'] == 68 for event in public['events'])
    assert any(start['heatId'] == '555' for start in public['starts'])
    with closing_db(root.parent / 'panel.sqlite3') as conn:
        assert tuple(conn.execute('''SELECT identity_hash,identity_number,identity_dates
            FROM athlete_live_tokens WHERE publication_id=?''', (target['publication_id'],)).fetchone()) == (
                original_identity, '42', json.dumps(['2026-12-28', '2026-12-29']))

    # Even all dates may move, but only when the previously confirmed nonempty
    # meet number remains identical and the catalogue accepts the new dates.
    resources['/globals']['sessions'][0]['date'] = '2026-12-30'
    resources['/globals']['sessions'][1]['date'] = '2026-12-31'
    resources['/events/bysession']['sessions'][0]['date'] = '2026-12-30'
    resources['/events/bysession']['sessions'][1]['date'] = '2026-12-31'
    shifted = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert shifted.status_code == 200, shifted.text
    assert shifted.json()['changed']

    last_good = (folder / 'athletes.json').read_bytes()
    resources['/globals']['number'] = '43'
    mismatch = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert mismatch.status_code == 409
    assert (folder / 'athletes.json').read_bytes() == last_good
    resources['/globals']['number'] = '42'
    resources['/globals']['city'] = 'Другой город'
    mismatch = client.post(sync_url, json={**target, 'resources': resources}, headers=auth)
    assert mismatch.status_code == 409
    assert (folder / 'athletes.json').read_bytes() == last_good
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_live_general_identity_requires_date_continuity_without_meet_number(prepared):
    """Matching name/city alone never switches to disjoint dates silently."""
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    update_synthetic_catalog_dates(root, [
        '2026-12-27', '2026-12-28', '2026-12-29', '2026-12-30'])
    source = sample_resources()  # No optional meet number.
    target = {'publication_id': '2026/GNP/01'}
    token = client.post('/api/athletes/live/token',
                        json={**target, 'expected_name': source['/globals']['name']}).json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    sync_url = '/api/athletes/live/sync'
    assert client.post(sync_url, json={**target, 'resources': source}, headers=auth).status_code == 200
    previous = (folder / 'athletes.json').read_bytes()
    # Both new dates match the catalogue/year, but neither overlaps the last
    # verified source and there is no nonempty meet number to distinguish it.
    for i, new_date in enumerate(('2026-12-29', '2026-12-30')):
        source['/globals']['sessions'][i]['date'] = new_date
        source['/events/bysession']['sessions'][i]['date'] = new_date
    rejected = client.post(sync_url, json={**target, 'resources': source}, headers=auth)
    assert rejected.status_code == 409
    assert (folder / 'athletes.json').read_bytes() == previous
    # Keeping one old known date permits editing the other session's date/ID.
    source['/globals']['sessions'][1]['date'] = '2026-12-28'
    source['/events/bysession']['sessions'][1]['date'] = '2026-12-28'
    source['/events/bysession']['sessions'][0]['id'] = '999'
    updated = client.post(sync_url, json={**target, 'resources': source}, headers=auth)
    assert updated.status_code == 200, updated.text
    assert updated.json()['changed']


def test_live_legacy_identity_migrates_from_published_snapshot(prepared):
    """Retain the original token when the *old* ID/date were edited later."""
    from backend.app import legacy_live_identity, live_identity
    from backend.db import closing_db, init_db, write_transaction
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    update_synthetic_catalog_dates(root, ['2026-12-27', '2026-12-28', '2026-12-29'])
    source = sample_resources()
    source['/globals']['number'] = '42'
    target = {'publication_id': '2026/GNP/01'}
    token = client.post('/api/athletes/live/token',
                        json={**target, 'expected_name': source['/globals']['name']}).json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    sync_url = '/api/athletes/live/sync'
    assert client.post(sync_url, json={**target, 'resources': source}, headers=auth).status_code == 200
    old_hash = legacy_live_identity(source)
    previous = (folder / 'athletes.json').read_bytes()
    db_path = root.parent / 'panel.sqlite3'
    # Simulate the original table layout from an installed legacy server.
    with closing_db(db_path) as conn, write_transaction(conn):
        conn.execute('DROP TABLE athlete_live_tokens')
        conn.execute('''CREATE TABLE athlete_live_tokens (
            publication_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
            expected_name TEXT NOT NULL, identity_hash TEXT,
            created_at TEXT NOT NULL, last_seen_at TEXT)''')
        conn.execute('''INSERT INTO athlete_live_tokens
            (publication_id,token_hash,expected_name,identity_hash,created_at,last_seen_at)
            VALUES(?,?,?,?,?,?)''', (target['publication_id'], hashlib.sha256(token.encode()).hexdigest(),
                                      source['/globals']['name'], old_hash, '2026-12-25T10:00:00Z',
                                      '2026-12-25T11:00:00Z'))
    init_db(db_path)
    with closing_db(db_path) as conn:
        existing = conn.execute('SELECT * FROM athlete_live_tokens').fetchone()
        assert existing['identity_hash'] == old_hash
        assert existing['identity_number'] == ''
        assert existing['identity_dates'] == '[]'
    # Old earliest date and first group ID differ from the current source:
    # the exact legacy hash no longer matches. The previously published model
    # is the only permitted migration proof (number 42 matches old hash).
    source['/globals']['sessions'][0]['date'] = '2026-12-29'
    source['/events/bysession']['sessions'][0]['date'] = '2026-12-29'
    source['/events/bysession']['sessions'][0]['id'] = '992'
    assert legacy_live_identity(source) != old_hash
    migrated = client.post(sync_url, json={**target, 'resources': source}, headers=auth)
    assert migrated.status_code == 200, migrated.text
    assert migrated.json()['changed']
    assert (folder / 'athletes.json').read_bytes() != previous
    with closing_db(db_path) as conn:
        bound = conn.execute('''SELECT token_hash,identity_hash,identity_number,identity_dates
            FROM athlete_live_tokens WHERE publication_id=?''', (target['publication_id'],)).fetchone()
        assert tuple(bound) == (
            hashlib.sha256(token.encode()).hexdigest(), live_identity(source), '42',
            json.dumps(['2026-12-28', '2026-12-29']))
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=auth).status_code == 200
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_live_legacy_identity_requires_cryptographic_proof(prepared):
    """No fallback that blindly trusts the same name/city and catalogue dates."""
    from backend.app import legacy_live_identity
    from backend.db import closing_db, write_transaction
    from backend.tests.test_live_info import sample_resources

    client, root, folder = prepared
    update_synthetic_catalog_dates(root, ['2026-12-27', '2026-12-28', '2026-12-29'])
    source = sample_resources()
    source['/globals']['number'] = '42'
    target = {'publication_id': '2026/GNP/01'}
    token = client.post('/api/athletes/live/token',
                        json={**target, 'expected_name': source['/globals']['name']}).json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    sync_url = '/api/athletes/live/sync'
    # A legacy token with no published snapshot is accepted only when the
    # source itself still matches the exact legacy hash.
    original_hash = legacy_live_identity(source)
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute('UPDATE athlete_live_tokens SET identity_hash=?',
                     (original_hash,))  # Not yet published.
    current = client.post(sync_url, json={**target, 'resources': source}, headers=auth)
    assert current.status_code == 200, current.text
    assert (folder / 'athletes.json').exists()

    # Force a different legacy bind with another optional number, then move
    # all schedule IDs; a same-name/same-city snapshot is not sufficient proof.
    wrong = json.loads(json.dumps(source))
    wrong['/globals']['number'] = '777'
    wrong_hash = legacy_live_identity(wrong)
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute("UPDATE athlete_live_tokens SET identity_hash=?,identity_dates='[]',identity_number=''",
                     (wrong_hash,))
    source['/events/bysession']['sessions'][0]['id'] = '999'
    previous = (folder / 'athletes.json').read_bytes()
    rejected = client.post(sync_url, json={**target, 'resources': source}, headers=auth)
    assert rejected.status_code == 409
    assert (folder / 'athletes.json').read_bytes() == previous


def test_live_connect_stale_reuse_and_explicit_replacement(prepared):
    from backend.db import closing_db, write_transaction

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    old_token = client.post('/api/athletes/live/token',
                            json={**target, 'expected_name': 'Кубок Водный'}).json()['token']
    ticket = client.post(base, json=target).json()['ticket']
    with TestClient(client.app) as sync:
        assert sync.post(base + '/preview', json={'ticket': ticket, 'current_token': old_token}).json()['reusable']
        # Simulate another concurrent writer replacing the live token while the
        # agent still displays its earlier "reusable" preview. The real manual
        # token endpoint also invalidates the ticket altogether.
        with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
            conn.execute('UPDATE athlete_live_tokens SET token_hash=? WHERE publication_id=?',
                         (hashlib.sha256(b'new-key').hexdigest(), target['publication_id']))
        blocked = sync.post(base + '/claim', json={'ticket': ticket, 'current_token': old_token})
        assert blocked.status_code == 409
        assert blocked.headers['cache-control'] == 'no-store'
        assert old_token not in blocked.text
        with closing_db(root.parent / 'panel.sqlite3') as conn:
            assert conn.execute('SELECT token_hash FROM athlete_live_tokens').fetchone()[0] == hashlib.sha256(b'new-key').hexdigest()
            assert conn.execute('SELECT ticket_hash FROM athlete_live_connect_tickets').fetchone()
        # Replacement requires an explicit confirmation; string booleans are
        # rejected rather than being truthy by accident.
        assert sync.post(base + '/claim',
                         json={'ticket': ticket, 'confirm_replace': 'yes'}).status_code == 422
        # A stale preview cannot authorize rotation even when the caller tries
        # to force confirm_replace: first recheck the changed remote state.
        assert sync.post(base + '/claim',
                         json={'ticket': ticket, 'confirm_replace': True}).status_code == 409
        assert sync.post(base + '/preview',
                         json={'ticket': ticket, 'current_token': old_token}).json()['reusable'] is False
        replaced = sync.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True})
        assert replaced.status_code == 200
        assert replaced.json()['reused'] is False
        assert replaced.json()['token'] not in {old_token, ticket}
        assert sync.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True}).status_code == 410
    assert not (folder / 'athletes.json').exists()


def test_live_connect_is_session_bound_and_never_uses_url_secrets(prepared):
    from backend.db import closing_db, write_transaction

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    assert client.post(base + '?ticket=url-secret', json=target).status_code == 400
    assert client.post(base, json={**target, 'unexpected': 'sensitive'}).status_code == 422
    assert client.post(base, json={**target, 'expected_name': 'A\nB'}).status_code == 422
    assert client.post(base, json={**target, 'expected_name': 'Valid\u202eHidden'}).status_code == 422
    assert client.post(base, json=target, headers={'Origin': 'https://other.invalid'}).status_code == 403
    issued = client.post(base, json=target).json()
    ticket = issued['ticket']
    with TestClient(client.app) as sync:
        for action in ('preview', 'claim'):
            response = sync.post(base + '/' + action + '?ticket=url-secret', json={'ticket': ticket})
            assert response.status_code == 400
            assert response.headers['cache-control'] == 'no-store'
            assert ticket not in response.text
        assert sync.post(base + '/preview',
                         json={'ticket': ticket, 'unexpected': 'very-secret'}).status_code == 422
        assert sync.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True,
                                                'unexpected': 'very-secret'}).status_code == 422
        assert sync.post(base + '/preview', json={'ticket': ticket}).status_code == 200
        # Active admin session is checked at every access, not only issuance.
        with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
            conn.execute("UPDATE sessions SET expires_at=0 WHERE token_hash=(SELECT session_hash FROM athlete_live_connect_tickets)")
        for action in ('preview', 'claim'):
            response = sync.post(base + '/' + action, json={'ticket': ticket})
            assert response.status_code == 410
            assert ticket not in response.text
        assert sync.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True}).status_code == 410
    with closing_db(root.parent / 'panel.sqlite3') as conn, write_transaction(conn):
        conn.execute('DELETE FROM sessions WHERE expires_at=0')
        assert conn.execute('SELECT count(*) FROM athlete_live_connect_tickets').fetchone()[0] == 0
    assert not (folder / 'athletes.json').exists()


def test_live_connect_expected_name_change_requires_replacement(prepared):
    from backend.db import closing_db

    client, root, folder = prepared
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    original = client.post('/api/athletes/live/token',
                           json={**target, 'expected_name': 'Прежнее название'}).json()['token']
    ticket = client.post(base, json={**target, 'expected_name': 'Уточнённое название'}).json()['ticket']
    with TestClient(client.app) as sync:
        preview = sync.post(base + '/preview', json={'ticket': ticket, 'current_token': original})
        assert preview.status_code == 200
        assert preview.json() == {**target, 'expected_name': 'Уточнённое название',
                                  'live_connected': True, 'reusable': False}
        assert sync.post(base + '/claim',
                         json={'ticket': ticket, 'current_token': original}).status_code == 409
        with closing_db(root.parent / 'panel.sqlite3') as conn:
            row = conn.execute('SELECT expected_name,token_hash FROM athlete_live_tokens').fetchone()
            assert tuple(row) == ('Прежнее название', hashlib.sha256(original.encode()).hexdigest())
        replaced = sync.post(base + '/claim', json={'ticket': ticket, 'confirm_replace': True})
        assert replaced.status_code == 200
        assert replaced.json()['reused'] is False
        assert replaced.json()['expected_name'] == 'Уточнённое название'
        assert replaced.json()['token'] != original
    assert not (folder / 'athletes.json').exists()


def test_live_connect_session_role_downgrade_and_existing_schema_upgrade(prepared):
    from backend.db import closing_db, init_db, write_transaction

    client, root, folder = prepared
    path = root.parent / 'panel.sqlite3'
    target = {'publication_id': '2026/GNP/01'}
    base = '/api/athletes/live/connect'
    issued = client.post(base, json=target).json()
    # Upgrade a database where the ticket table predates preview tracking.
    with closing_db(path) as conn, write_transaction(conn):
        stored = conn.execute('SELECT * FROM athlete_live_connect_tickets').fetchone()
        conn.execute('DROP TABLE athlete_live_connect_tickets')
        conn.execute('''CREATE TABLE athlete_live_connect_tickets (
            publication_id TEXT PRIMARY KEY,
            ticket_hash TEXT NOT NULL UNIQUE,
            session_hash TEXT NOT NULL REFERENCES sessions(token_hash) ON DELETE CASCADE,
            expected_name TEXT NOT NULL,
            expires_at INTEGER NOT NULL
        )''')
        conn.execute('''INSERT INTO athlete_live_connect_tickets
            (publication_id,ticket_hash,session_hash,expected_name,expires_at) VALUES(?,?,?,?,?)''',
                     tuple(stored)[:5])
    init_db(path)
    with closing_db(path) as conn:
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(athlete_live_connect_tickets)')}
        assert {'previewed_at', 'previewed_token_hash', 'previewed_live_name'} <= columns
        assert conn.execute('SELECT previewed_at FROM athlete_live_connect_tickets').fetchone()[0] is None

    with TestClient(client.app) as sync:
        assert sync.post(base + '/claim', json={'ticket': issued['ticket']}).status_code == 409
        assert sync.post(base + '/preview', json={'ticket': issued['ticket']}).status_code == 200
        # A session that still exists does not authorize an old ticket if the
        # originating user loses admin privileges.
        with closing_db(path) as conn, write_transaction(conn):
            conn.execute("UPDATE users SET role='viewer' WHERE username='admin'")
        assert sync.post(base + '/claim', json={'ticket': issued['ticket']}).status_code == 410
        assert sync.post(base + '/preview', json={'ticket': issued['ticket']}).status_code == 410
    with closing_db(path) as conn:
        assert not conn.execute('SELECT 1 FROM athlete_live_tokens').fetchone()
    assert not (folder / 'athletes.json').exists()


def test_live_token_identity_revoke_and_equal_sources(prepared):
    from backend.tests.test_live_info import sample_resources
    client, _, folder = prepared
    publication_id = '2026/GNP/01'
    resources = sample_resources()
    for session in resources['/globals']['sessions'] + resources['/events/bysession']['sessions']:
        session['date'] = '2026-12-25'
    for event in resources['/events'].values():
        if isinstance(event, dict) and 'date' in event:
            event['date'] = '2026-12-25'
    resources['/athletes'][0]['license'] = 'PRIVATE_NOT_FOR_PUBLICATION'
    target = {'publication_id': publication_id}
    body = {**target, 'resources': resources}
    assert client.post('/api/athletes/live/sync', json=body).status_code == 401
    issued = client.post('/api/athletes/live/token', json={**target, 'expected_name': resources['/globals']['name']})
    assert issued.status_code == 200
    token = issued.json()['token']
    auth = {'Authorization': 'Bearer ' + token}
    status_url = '/api/athletes/status?publication_id=' + publication_id
    status = client.get(status_url).json()
    assert status['live_connected'] and not status['live_bound'] and not status['published']
    assert status['live_last_seen_at'] is None
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=auth).status_code == 409
    assert client.post('/api/athletes/live/heartbeat', json=target).status_code == 401
    assert token not in json.dumps(status)
    assert client.post('/api/athletes/live/sync', json={**body, 'publication_id': '2026/GNP/02'}, headers=auth).status_code == 401
    original_name = resources['/globals']['name']
    resources['/globals']['name'] = 'Другие соревнования'
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 409
    assert not (folder / 'athletes.json').exists()
    resources['/globals']['name'] = original_name
    first = client.post('/api/athletes/live/sync', json=body, headers=auth)
    assert first.status_code == 200, first.text
    assert first.json()['changed']
    published = (folder / 'athletes.json').read_bytes()
    html = (folder / 'athletes.html').read_bytes()
    assert b'PRIVATE_NOT_FOR_PUBLICATION' not in published
    assert json.loads(published)['source'] == 'live-info'
    assert client.get(status_url).json()['live_bound']
    assert client.get(status_url).json()['live_last_seen_at']
    heartbeat = client.post('/api/athletes/live/heartbeat', json=target, headers=auth)
    assert heartbeat.status_code == 200
    assert heartbeat.json() == {'published': True, 'revision': first.json()['revision'], 'changed': False}
    assert (folder / 'athletes.json').read_bytes() == published
    assert client.post('/api/athletes/live/heartbeat', json={'publication_id': '2026/GNP/02'}, headers=auth).status_code == 401
    repeated = client.post('/api/athletes/live/sync', json=body, headers=auth)
    assert repeated.status_code == 200 and not repeated.json()['changed']
    assert (folder / 'athletes.json').read_bytes() == published
    old_city = resources['/globals']['city']
    resources['/globals']['city'] = 'Другой город'
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 409
    assert (folder / 'athletes.json').read_bytes() == published
    resources['/globals']['city'] = old_city
    heat_key = next(k for k in resources if k.startswith('/heats/byid/'))
    heat = resources.pop(heat_key)
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 422
    assert (folder / 'athletes.json').read_bytes() == published
    resources[heat_key] = heat
    resources['/athletes'][0]['firstname'] = 'Новое имя'
    changed = client.post('/api/athletes/live/sync', json=body, headers=auth)
    assert changed.status_code == 200 and changed.json()['changed']
    assert (folder / 'athletes.html').read_bytes() == html  # live updates are JSON-only
    assert (folder / 'athletes.json').read_bytes() != published
    assert client.post('/api/athletes/live/revoke', json=target).json()['revoked']
    assert client.post('/api/athletes/live/heartbeat', json=target, headers=auth).status_code == 401
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 401
    issued = client.post('/api/athletes/live/token', json={**target, 'expected_name': original_name})
    auth = {'Authorization': 'Bearer ' + issued.json()['token']}
    review = client.post('/api/athletes/check', json=payload()).json()
    assert client.post('/api/athletes/publish', json={**target, 'review_id': review['review_id']}).status_code == 200
    status = client.get(status_url).json()
    assert status['source'] == 'lenex' and status['live_connected']
    assert not status['live_bound']  # newly rotated manual token is still unbound
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 200
    assert client.get(status_url).json()['source'] == 'live-info'
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_live_ambiguous_heat_is_published_unassigned_not_http_422(prepared, monkeypatch):
    from backend.tests.test_live_info import add_conflicting_heat, sample_resources
    client, _, folder = prepared
    publication_id = '2026/GNP/01'
    resources = sample_resources()
    for session in resources['/globals']['sessions'] + resources['/events/bysession']['sessions']:
        session['date'] = '2026-12-25'
    resources['/events']['9001']['number'] = 68
    resources['/entries/68'] = resources.pop('/entries/1')
    target = {'publication_id': publication_id}
    body = {**target, 'resources': resources}
    issued = client.post('/api/athletes/live/token', json={**target, 'expected_name': resources['/globals']['name']})
    assert issued.status_code == 200
    auth = {'Authorization': 'Bearer ' + issued.json()['token']}
    sync_url = '/api/athletes/live/sync'
    status_url = '/api/athletes/status?publication_id=' + publication_id

    first = client.post(sync_url, json=body, headers=auth)
    assert first.status_code == 200, first.text
    published = (folder / 'athletes.json').read_bytes()
    html = (folder / 'athletes.html').read_bytes()
    previous_status = client.get(status_url).json()
    # Detect accidental last_seen writes even when tests run in the same second.
    monkeypatch.setattr('backend.app.utc_now', lambda: '2026-12-26T00:00:00Z')
    add_conflicting_heat(resources)
    resources['/heats/byid/103']['entries'][0]['nametext'] = 'PRIVATE_ATHLETE_NAME'
    # The existing result 500 explicitly names heat 101 and remains reliable
    # even when an older duplicate entry appears in heat 103. Start 700 has
    # only contradictory heat *entries* and no authoritative result heat.
    resources['/entries/68']['entries'].append({'id': '700', 'athleteid': '2', 'clubid': '31'})
    resources['/heats/byid/101']['entries'].append({'id': '700', 'athleteid': '2', 'lane': 5})
    resources['/heats/byid/103']['entries'].append({'id': '700', 'athleteid': '2', 'lane': 3})
    ambiguous = client.post(sync_url, json=body, headers=auth)
    assert ambiguous.status_code == 200, ambiguous.text
    assert ambiguous.json()['changed']
    assert ambiguous.headers['cache-control'] == 'no-store'
    assert (folder / 'athletes.json').read_bytes() != published
    public = json.loads((folder / 'athletes.json').read_bytes())
    starts = [s for s in public['snapshot']['starts'] if s['resultId'] == '500']
    assert len(starts) == 1
    assert starts[0]['heatId'] == '101' and starts[0]['lane'] == 3
    assert starts[0]['result'] == '30.03'
    unsure = [s for s in public['snapshot']['starts']
              if s['resultId'] is None and s['eventId'] == '9001']
    assert len(unsure) == 1
    assert unsure[0]['heatId'] is None and unsure[0]['lane'] is None
    assert b'PRIVATE_ATHLETE_NAME' not in (folder / 'athletes.json').read_bytes()
    assert (folder / 'athletes.html').read_bytes() == html
    updated_status = client.get(status_url).json()
    assert updated_status['live_bound'] and updated_status['source'] == 'live-info'
    assert updated_status['live_last_seen_at'] == '2026-12-26T00:00:00Z'
    assert updated_status['revision'] != previous_status['revision']
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'

    # Once the source is consistent again, a WDR without a heat may be published.
    resources['/heats/byid/103']['entries'].clear()
    resources['/heats/byid/101']['entries'].pop()
    resources['/entries/68']['entries'][-1].update(status='6', heatid='0', lane=0)
    recovered = client.post(sync_url, json=body, headers=auth)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()['changed']
    assert recovered.json()['revision'] != first.json()['revision']


def test_live_optional_tables_public_projection():
    from backend.athlete_pages.standings import optional_tables
    source = {'/medals': {'categories': [{'name': 'Общий', 'teams': [{'name': 'Клуб', 'place': 1, 'medals': [3, 2, 1]}]}]},
              '/pointscores': [{'id': 42, 'name': 'Очки'}],
              '/pointscores/42': {'id': 42, 'name': 'Очки', 'categories': [{'name': 'Все', 'teams': [{'name': 'Клуб', 'place': 1, 'points': 123}]}]},
              '/records': [{'id': 1, 'name': 'Рекорды'}],
              '/records/1': {'id': 1, 'name': 'Рекорды', 'records': [{'name': 'Имя', 'swimtime': '30.01', 'clubname': 'Клуб', 'meet': {'date': '2026-01-01', 'name': 'Старт'}, 'license': 'hidden'}]}}
    standings, records = optional_tables(source)
    assert standings[0].rows[0].medals == (3, 2, 1)
    assert standings[1].rows[0].points == 123
    assert records[0].result == '30.01' and 'license' not in records[0].model_dump()
