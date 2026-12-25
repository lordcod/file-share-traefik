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
    assert status['source'] == 'lenex' and not status['live_connected']
    assert client.post('/api/athletes/live/sync', json=body, headers=auth).status_code == 401
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'


def test_live_conflicting_heat_error_preserves_last_good_publication(prepared, monkeypatch):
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
    rejected = client.post(sync_url, json=body, headers=auth)
    assert rejected.status_code == 422
    assert rejected.json() == {
        'detail': 'Live Info содержит противоречивое распределение по заплывам.',
        'errors': [{'field': 'resources', 'code': 'conflicting_heat_assignment', 'event': 68}],
    }
    assert rejected.headers['cache-control'] == 'no-store'
    assert (folder / 'athletes.json').read_bytes() == published
    assert (folder / 'athletes.html').read_bytes() == html
    assert client.get(status_url).json() == previous_status
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'

    # Once the source is consistent again, a WDR without a heat may be published.
    resources['/heats/byid/103']['entries'].clear()
    resources['/entries/68']['entries'].append({'id': '700', 'athleteid': '2', 'clubid': '31',
                                                 'status': '6', 'heatid': '0', 'lane': 0})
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
