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
    one = data['meet']['athletes'][0]['races'][0]
    assert (one['heat'], one['lane'], one['time'], one['timeType']) == (3, 4, '09:16', 'heat')
    two = data['meet']['athletes'][1]['races'][0]
    assert (two['time'], two['timeType'], two['heat'], two['lane'], two['status']) == ('09:00', 'session', None, None, 'DNS')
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
    races = [person['races'][0] for person in dataset['meet']['athletes']]
    assert all(race['name'].startswith('4×50 м') for race in races)
    assert all(race['team'] == 'Первый состав' for race in races)
    assert all((race['heat'], race['lane'], race['time']) == (2, 2, '10:11') for race in races)


def test_reject_dtd_and_invalid_data():
    with pytest.raises(ValueError, match='DTD'):
        parse_lenex(b'<!DOCTYPE LENEX [<!ENTITY x "danger">]><LENEX/>', 'a.lef')
    with pytest.raises(ValueError, match='Не удалось разобрать'):
        parse_lenex(b'<LENEX>', 'a.lef')
    with pytest.raises(ValueError, match='расширением'):
        parse_lenex(SAMPLE, 'a.pdf')
    with pytest.raises(ValueError, match='Неверный путь'):
        publication_location(Path('C:/'), '2026/../GNP')


def test_preview_publish_updates_only_athletes(prepared):
    client, root, folder = prepared
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['published'] is False
    params = payload()
    result = client.post('/api/athletes/check', json=params)
    assert result.status_code == 200, result.text
    review = result.json()
    assert review['summary']['races'] == 2
    assert review['source_sha256'] == hashlib.sha256(SAMPLE).hexdigest()
    assert not (folder / 'athletes.html').exists()

    invalid = client.post('/api/athletes/publish', json={**params, 'source_sha256': '0' * 64})
    assert invalid.status_code == 409
    assert not (folder / 'athletes.html').exists()

    publication = client.post('/api/athletes/publish', json={**params, 'source_sha256': review['source_sha256']})
    assert publication.status_code == 200, publication.text
    assert publication.json()['url'] == '/2026/GNP/01/athletes.html'
    html = (folder / 'athletes.html').read_text(encoding='utf-8')
    assert embedded_data(html)['meet']['athletes'][0]['last'] == 'Соколова'
    assert 'Кубок Водный' in html
    assert 'swimtab-data' in html
    assert 'ВЫМЫШЛЕНЫ' not in html
    assert 'athletes/' not in html
    assert 'href="./style.css"' not in html
    assert 'src="./public.js"' not in html
    assert 'backend/athlete_pages' not in html
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    assert client.get('/api/athletes/status?publication_id=2026/GNP/01').json()['published'] is True

    again = client.post('/api/athletes/publish', json={**params, 'source_sha256': review['source_sha256']})
    assert again.status_code == 200
    assert (folder / 'index.html').read_text(encoding='utf-8') == 'Original SPLASH content'
    assert not any(path.name.startswith('.athletes-') for path in folder.iterdir())


def test_template_escapes_all_untrusted_metadata():
    dataset, _ = parse_lenex(SAMPLE, 'meet.lef')
    attack = '</script><img src=x onerror=alert(1)>'
    dataset['meet']['name'] = attack
    dataset['meet']['city'] = '<b>city</b>'
    dataset['meet']['athletes'][0]['last'] = attack
    page = build_html(dataset, '2026/GNP/01').decode('utf-8')
    assert '<img src=x onerror=alert(1)>' not in page
    assert '<b>city</b>' not in page
    assert '&lt;b&gt;city&lt;/b&gt;' in page
    assert embedded_data(page)['meet']['athletes'][0]['last'] == attack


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
