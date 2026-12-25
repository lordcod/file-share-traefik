"""Allow-listed public projections of the optional Live Info tables."""
from .model import Record, Standings, StandingsRow


def _text(value):
    return str(value or '').strip()


def _number(value):
    return int(value) if value not in (None, '') else None


def _list(value):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError('Некорректная таблица Live Info.')
    return value


def optional_tables(resources):
    standings, records = [], []
    medals = resources.get('/medals', {'categories': []})
    for category in _list(medals['categories']):
        rows = []
        for team in _list(category['teams']):
            rows.append(StandingsRow(name=_text(team['name']), place=_number(team.get('place')),
                                     medals=tuple(int(n) for n in team['medals'])))
        if rows:
            standings.append(Standings(name='Медальный зачёт', category=_text(category['name']),
                                       kind='medals', rows=rows))
    for item in _list(resources.get('/pointscores', [])):
        detail = resources[f'/pointscores/{item["id"]}']
        if str(detail['id']) != str(item['id']):
            raise ValueError('ID очкового зачёта не совпадает.')
        for category in _list(detail['categories']):
            rows = [StandingsRow(name=_text(team['name']), place=_number(team.get('place')),
                                 points=_number(team.get('points'))) for team in _list(category['teams'])]
            if rows:
                standings.append(Standings(name=_text(detail['name']), category=_text(category['name']),
                                           kind='points', rows=rows))
    for item in _list(resources.get('/records', [])):
        detail = resources[f'/records/{item["id"]}']
        if str(detail['id']) != str(item['id']):
            raise ValueError('ID списка рекордов не совпадает.')
        for row in _list(detail['records']):
            athlete = _text(row.get('name')) or ' '.join(filter(None, (_text(row.get('lastname')), _text(row.get('firstname')))))
            result = _text(row.get('swimtime'))
            if not athlete or not result or row.get('clubname') == '???' or str(row.get('agetext')) == '99':
                continue
            meet = row.get('meet') or {}
            records.append(Record(name=_text(row.get('recordname') or detail['name']), athlete=athlete,
                                  club=_text(row.get('clubname')), result=result,
                                  date=_text(meet.get('date')), meet=_text(meet.get('name'))))
    return tuple(standings), tuple(records)
