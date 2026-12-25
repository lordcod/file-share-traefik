#!/usr/bin/env python3
"""Run authenticated HTTPS Live Info smoke only against an isolated test publication."""
import copy
import json
import os
import re
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


base = os.environ.get('PANEL_SMOKE_BASE', 'https://panel.swimtab.ru').rstrip('/')
public = os.environ.get('PANEL_SMOKE_PUBLIC', 'https://swimtab.ru').rstrip('/')
publication = os.environ['PANEL_SMOKE_ATHLETES_PUBLICATION']
assert re.fullmatch(r'\d{4}/SWIMTAB_TEST_[A-Za-z0-9_-]+/[A-Za-z0-9_-]+', publication)
resources = json.loads(Path(os.environ['PANEL_SMOKE_LIVE_FIXTURE']).read_text(encoding='utf-8'))
target = {'publication_id': publication}


def request(url, body=None, headers=None, expect=200):
    data = None if body is None else json.dumps(body).encode('utf-8')
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json', **(headers or {})}
    try:
        response = urlopen(Request(url, data=data, headers=headers), timeout=30)
    except HTTPError as exc:
        response = exc
    with response:
        assert response.code == expect, (url, response.code, expect)
        return response.read(), response.headers


def post(path, body, headers=None, expect=200):
    result, _ = request(base + '/api/athletes/' + path, body, headers, expect)
    return json.loads(result)


def main():
    login, headers = request(base + '/api/auth/login', {'username': os.environ['FTP_USER'], 'password': os.environ['FTP_PASSWORD']})
    cookies = SimpleCookie()
    cookies.load(headers['Set-Cookie'])
    admin = {'Cookie': 'swimtab_session=' + cookies['swimtab_session'].value,
             'X-CSRF-Token': json.loads(login)['csrf_token']}
    try:
        status_url = base + '/api/athletes/status?publication_id=' + quote(publication, safe='')
        status, _ = request(status_url, headers=admin)
        assert not json.loads(status)['published']
        token = post('live/token', {**target, 'expected_name': resources['/globals']['name']}, admin)['token']
        agent = {'Authorization': 'Bearer ' + token}
        body = {**target, 'resources': resources}
        post('live/sync', body, expect=401)
        first = post('live/sync', body, agent)
        assert first['changed'] and first['published']
        data_url = public + '/' + quote(publication, safe='/') + '/athletes.json'
        before, data_headers = request(data_url)
        assert json.loads(before)['revision'] == first['revision'] and 'no-cache' in data_headers['Cache-Control']
        html_url = data_url.removesuffix('json') + 'html'
        html, _ = request(html_url)
        assert b'id="swimtab-data"' in html and b'athletes.json' in html
        assert not post('live/sync', body, agent)['changed']
        heartbeat = post('live/heartbeat', target, agent)
        assert heartbeat == {'published': True, 'revision': first['revision'], 'changed': False}
        assert request(data_url)[0] == before
        status, _ = request(status_url, headers=admin)
        assert json.loads(status)['live_last_seen_at']
        wrong = copy.deepcopy(body)
        wrong['resources']['/globals']['name'] = 'Wrong competition'
        post('live/sync', wrong, agent, expect=409)
        assert request(data_url)[0] == before
        updated = copy.deepcopy(body)
        updated['resources']['/athletes'][0]['firstname'] += ' updated'
        next_result = post('live/sync', updated, agent)
        assert next_result['changed'] and next_result['revision'] != first['revision']
        assert json.loads(request(data_url)[0])['revision'] == next_result['revision']
        assert request(html_url)[0] == html
        post('live/revoke', target, admin)
        post('live/sync', body, agent, expect=401)
        post('live/heartbeat', target, agent, expect=401)
        print('HTTPS live sync: token scope, publish, heartbeat, no-change, wrong meet rejection, JSON-only update, revocation OK')
    finally:
        post('live/revoke', target, admin)
        request(base + '/api/auth/logout', {}, admin)


if __name__ == '__main__':
    main()
