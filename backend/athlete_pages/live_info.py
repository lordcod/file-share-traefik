"""Normalize read-only Splash Live Info HTTP resources into athlete-page data.

``resources`` contains decoded responses indexed by their exact GET paths.  This
module neither opens connections nor persists the source payload.  In
particular, event IDs, programme numbers and heat IDs are different namespaces.
"""

from __future__ import annotations

from datetime import date
import hashlib
import re
from typing import Any

from .model import (
    Athlete, Club, CompetitionSnapshot, Event, Heat, Meet, Place, Session,
    Start, MAX_ATHLETES, MAX_RACES,
)


_DAYS = ('понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье')
_MONTHS = ('', 'января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля',
           'августа', 'сентября', 'октября', 'ноября', 'декабря')
_STROKES = {'1': 'вольный стиль', '2': 'на спине', '3': 'брасс',
            '4': 'баттерфляй', '5': 'комплексное плавание'}
_GENDERS = {'1': 'Юноши', '2': 'Девушки', '3': 'Смешанная'}
# The same LENEX round codes as meetliveinfo.models.enums.Round.
_ROUNDS = {'1': 'TIM', '2': 'PRE', '3': 'SOP', '6': 'SEM',
           '7': 'SOP', '9': 'FIN'}
_RESULT_STATUSES = {'DNS', 'DNF', 'DSQ', 'WDR', 'SICK', 'OTL', 'EXH', 'DOPING', 'RJC'}
# Independently verified Splash RESULTSTATUS ordinals (WDR=6, DNS=3, DSQ=2).
_RESULT_STATUS_CODES = {'0': None, '2': 'DSQ', '3': 'DNS', '6': 'WDR'}
_BAD_TIME = {'', '0', '0.00', '00.00', '0:00.00', 'NT', 'N.T.'}


class ConflictingHeatAssignment(ValueError):
    """One start is assigned to multiple heats; only the programme number is public."""

    def __init__(self, event_number: int):
        super().__init__('Live Info содержит противоречивое распределение по заплывам.')
        self.event_number = event_number


def _id(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _required_id(value: Any, label: str) -> str:
    identity = _id(value)
    if not identity:
        raise ValueError(f'Отсутствует идентификатор: {label}.')
    return identity


def _items(value: Any, label: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f'Ожидается список: {label}.')
    if any(not isinstance(item, dict) for item in value):
        raise ValueError(f'Неверный элемент списка: {label}.')
    return value


def _object(resources: dict, path: str) -> dict:
    value = resources.get(path)
    if not isinstance(value, dict):
        raise ValueError(f'Не получен объект Live Info: {path}.')
    return value


def _dictionary_records(payload: dict, path: str) -> dict[str, dict]:
    records = {}
    for key, value in payload.items():
        if key in {'buildnr', 'lastupdate'}:
            continue
        if not isinstance(value, dict):
            raise ValueError(f'Неверная запись в {path}: {key}.')
        identity = _required_id(value.get('id'), f'{path}:{key}')
        if str(key) != identity:
            raise ValueError(f'ID записи {path} не совпадает с ключом.')
        if identity in records:
            raise ValueError(f'Повторяется ID в {path}.')
        records[identity] = value
    return records


def _clock(value: Any) -> str | None:
    text = _id(value)
    return text or None


def _optional_int(value: Any, label: str) -> int | None:
    if value is None or value == '':
        return None
    try:
        return int(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f'Неверное число {label}: {value!r}.') from exc


def _date(value: Any, label: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError) as exc:
        raise ValueError(f'Неизвестная дата {label}.') from exc


def _day(value: date) -> str:
    return f'{value.day} {_MONTHS[value.month]}, {_DAYS[value.weekday()]}'


def _date_range(dates: list[date]) -> str:
    first, last = min(dates), max(dates)
    return first.strftime('%d.%m.%Y') if first == last else (
        first.strftime('%d.%m') + '–' + last.strftime('%d.%m.%Y'))


def _event_name(payload: dict) -> str:
    distance = _id(payload.get('distance'))
    distance = re.sub(r'\s*x\s*', '×', distance, flags=re.IGNORECASE)
    distance = re.sub(r'(?<=\d)\s*m\b', ' м', distance, flags=re.IGNORECASE)
    stroke_code = _id(payload.get('stroke'))
    stroke = _STROKES.get(stroke_code, stroke_code)
    return ' '.join(x for x in (distance, stroke) if x) or (
        f'Дистанция № {payload["number"]}')


def _result_time(value: Any) -> str | None:
    text = _id(value)
    return text if text.upper() not in _BAD_TIME else None


def _official(explicit: Any, status: Any = None) -> bool | None:
    if isinstance(explicit, bool):
        return explicit
    code = _optional_int(status, 'status')
    if code == 5:
        return True
    if code == 4:
        return False
    return None


def _athlete_identity(raw_id: str) -> str:
    # Live Info athlete.id is the source LENEX athleteid, verified against the
    # same Meet Manager export.  Keep links stable when switching feed type.
    return 'a-' + hashlib.sha256(f'lenex|{raw_id}'.encode('utf-8')).hexdigest()[:18]


def normalize_live_info(resources: dict[str, Any]) -> CompetitionSnapshot:
    """Produce a validated snapshot without guessing absent identities or relay legs.

    Results from multiple age-group tables describe the same physical start;
    their places are aggregated, while duplicate entries from event and heat
    resources are merged by the source entry/result ID.
    """
    if not isinstance(resources, dict):
        raise ValueError('Ожидается словарь ответов Live Info.')
    globals_ = _object(resources, '/globals')
    events_raw = _dictionary_records(_object(resources, '/events'), '/events')
    groups = _object(resources, '/events/bysession')
    athlete_raw = _items(resources.get('/athletes'), '/athletes')
    club_raw = _items(resources.get('/clubs'), '/clubs')
    if not events_raw or not athlete_raw:
        raise ValueError('Live Info не содержит дистанций или спортсменов.')
    if len(athlete_raw) > MAX_ATHLETES:
        raise ValueError('Слишком много спортсменов Live Info.')

    globals_sessions = {}
    for data in _items(globals_.get('sessions'), '/globals.sessions'):
        number = _required_id(data.get('number'), '/globals.session.number')
        if number in globals_sessions:
            raise ValueError('Повторяется номер сессии Live Info.')
        globals_sessions[number] = data

    sessions = []
    event_sessions: dict[str, str] = {}
    bysession_heats: dict[str, set[str]] = {}
    bysession_events: dict[str, dict] = {}
    for source in _items(groups.get('sessions'), '/events/bysession.sessions'):
        sid = _required_id(source.get('id'), 'session.id')
        number = _required_id(source.get('number'), 'session.number')
        if number not in globals_sessions or any(s.id == sid for s in sessions):
            raise ValueError('Несогласованные идентификаторы сессий Live Info.')
        authoritative = globals_sessions[number]
        if source.get('date') and authoritative.get('date') and (
                str(source['date']) != str(authoritative['date'])):
            raise ValueError('Не совпадают даты сессии Live Info.')
        day = _date(source.get('date') or authoritative.get('date'), sid)
        sessions.append(Session(id=sid, date=day, day=_day(day),
                                num=int(number), time=_clock(source.get('time') or authoritative.get('time'))))
        for item in _items(source.get('events'), f'session {sid}.events'):
            eid = _required_id(item.get('id'), f'session {sid}.event.id')
            if eid in event_sessions or eid not in events_raw:
                raise ValueError(f'Событие {eid} отсутствует или включено в несколько сессий.')
            event_sessions[eid] = sid
            bysession_events[eid] = item
            bysession_heats[eid] = {
                _required_id(h.get('id'), 'session event heat.id')
                for h in _items(item.get('heats', []), 'session event.heats')
            }
    if set(globals_sessions) != {str(s.num) for s in sessions}:
        raise ValueError('Часть сессий отсутствует в /events/bysession.')
    if set(event_sessions) != set(events_raw):
        raise ValueError('Нельзя определить сессию для всех событий Live Info.')

    events = []
    heats = []
    heat_events: dict[str, str] = {}
    event_by_address: dict[str, str] = {}
    event_numbers: dict[str, int] = {}
    for eid, payload in events_raw.items():
        raw_number = payload.get('number')
        if not (type(raw_number) is int or isinstance(raw_number, str) and
                re.fullmatch(r'[+-]?[0-9]+', raw_number.strip())):
            raise ValueError('Некорректный номер программы Live Info.')
        number = int(raw_number)
        event_numbers[eid] = number
        for address in (str(number), eid, _id(payload.get('eid'))):
            if address:
                if address in event_by_address and event_by_address[address] != eid:
                    raise ValueError(f'Неоднозначная адресация события: {address}.')
                event_by_address[address] = eid
        events.append(Event(id=eid, sessionId=event_sessions[eid], num=number,
                            name=_event_name(payload),
                            gender=_GENDERS.get(_id(payload.get('gender')), 'Участники'),
                            time=_clock(payload.get('time')),
                            round=_ROUNDS.get(_id(payload.get('round')), _clock(payload.get('round'))),
                            status=_optional_int(bysession_events[eid].get('status'), 'event.status'),
                            official=_official(bysession_events[eid].get('official'),
                                               bysession_events[eid].get('status'))))
        local_heats = set()
        for item in _items(payload.get('heats', []), f'event {eid}.heats'):
            hid = _required_id(item.get('id'), f'event {eid}.heat.id')
            if hid in heat_events:
                raise ValueError(f'Повторяется ID заплыва: {hid}.')
            heat_events[hid] = eid
            local_heats.add(hid)
            code = _optional_int(item.get('code'), 'heat.code')
            if code is None:
                raise ValueError(f'Нет номера заплыва: {hid}.')
            info = item.get('heatinfo') or {}
            direct = resources.get(f'/heats/byid/{hid}')
            direct_status = direct.get('status') if isinstance(direct, dict) else None
            heats.append(Heat(id=hid, eventId=eid, num=code,
                              time=_clock(item.get('time') or info.get('time')),
                              status=_optional_int(direct_status if direct_status is not None
                                                   else item.get('status'), 'heat.status')))
        if bysession_heats[eid] != local_heats:
            raise ValueError(f'Заплывы события {eid} отличаются от /events/bysession.')

    clubs = []
    club_ids = set()
    for raw in club_raw:
        cid = _required_id(raw.get('id'), 'club.id')
        if cid in club_ids:
            raise ValueError(f'Повторяется клуб {cid}.')
        club_ids.add(cid)
        clubs.append(Club(id=cid, name=_id(raw.get('name'))))
    athletes = []
    athlete_ids = set()
    athlete_links = {}
    for raw in athlete_raw:
        aid = _required_id(raw.get('id'), 'athlete.id')
        if aid in athlete_ids:
            raise ValueError(f'Повторяется спортсмен {aid}.')
        athlete_ids.add(aid)
        athlete_links[aid] = _athlete_identity(aid)
        cid = _id(raw.get('clubid'))
        if cid not in club_ids:
            if cid not in {'', '0'}:
                raise ValueError(f'Спортсмен {aid} ссылается на отсутствующий клуб {cid}.')
            cid = '0'
            if cid not in club_ids:
                club_ids.add(cid)
                clubs.append(Club(id=cid, name=''))
        # New agents transmit the year only. Keep compatibility with v0.1.
        born = _id(raw.get('birthdate'))
        year = _optional_int(raw.get('birthyear'), 'athlete.birthyear')
        if year is not None and not 1 <= year <= 9999:
            raise ValueError('Некорректный год рождения спортсмена.')
        if born:
            legacy_year = _date(born, f'athlete {aid}.birthdate').year
            if year is not None and year != legacy_year:
                raise ValueError('Несогласованный год рождения спортсмена.')
            year = legacy_year
        athletes.append(Athlete(id=athlete_links[aid], clubId=cid, last=_id(raw.get('lastname')),
                                first=_id(raw.get('firstname')), year=year))

    agegroups_raw = resources.get('/agegroups', {})
    if not isinstance(agegroups_raw, dict):
        raise ValueError('Неверный список возрастных групп Live Info.')
    agegroup_names = {k: _id(v.get('name')) for k, v in agegroups_raw.items()
                      if isinstance(v, dict)}

    # A missing endpoint is an incomplete download, not evidence that no one
    # entered or finished that event.  Refuse to publish a truncated snapshot.
    for eid, event in events_raw.items():
        addresses = {str(event['number']), eid, _id(event.get('eid'))}
        for kind in ('entries', 'results'):
            if not any(f'/{kind}/{address}' in resources for address in addresses if address):
                raise ValueError(f'Отсутствует полный ответ /{kind} для события {eid}.')
    for hid in heat_events:
        if f'/heats/byid/{hid}' not in resources:
            raise ValueError(f'Не получен заплыв /heats/byid/{hid}.')

    starts: dict[tuple[str, str], dict[str, Any]] = {}

    def merge(eid: str, record: dict, hid: str | None = None,
              result: bool = False, rank_category: str | None = None) -> None:
        if not isinstance(record, dict):
            raise ValueError('Старт Live Info должен быть объектом.')
        rid = _required_id(record.get('id'), f'event {eid}.entry.id')
        key = (eid, rid)
        current = starts.setdefault(key, {'record': {}, 'result': False, 'heat': None,
                                         'places': set(), 'official': None})
        for field in ('athleteid', 'clubid', 'uniqueid'):
            old, new = current['record'].get(field), record.get(field)
            if old not in ('', None) and new not in ('', None) and _id(old) != _id(new):
                raise ValueError(f'Несогласованное поле {field} у старта {rid}.')
        old_roster, new_roster = current['record'].get('athletes'), record.get('athletes')
        if old_roster and new_roster:
            def roster_ids(values):
                return sorted((_id(a.get('id')), a.get('position')) for a in
                              _items(values, f'relay {rid}.athletes'))
            if roster_ids(old_roster) != roster_ids(new_roster):
                raise ValueError(f'Несогласованный состав эстафеты {rid}.')
        current['record'].update({k: v for k, v in record.items() if v is not None and v != ''})
        record_heat = _id(record.get('heatid'))
        # Splash uses zero for an unassigned start. It must not erase a heat
        # established by another resource, or mask an invalid positive ID.
        for assigned_heat in (record_heat if record_heat not in ('', '0') else None, hid):
            if not assigned_heat:
                continue
            if heat_events.get(assigned_heat) != eid:
                raise ValueError(f'Заплыв {assigned_heat} не относится к дистанции {eid}.')
            if current['heat'] and current['heat'] != assigned_heat:
                raise ConflictingHeatAssignment(event_numbers[eid])
            current['heat'] = assigned_heat
        if result:
            current['result'] = True
            place = _optional_int(record.get('place'), 'result.place')
            if place is not None and place > 0:
                current['places'].add((rank_category, place))

    # GET responses may arrive in any order.  Apply event entries first, then
    # age-group results, then the most recent direct heat view consistently.
    def resource_order(item):
        path = item[0]
        kind = (0 if path.startswith('/entries/') else
                1 if path.startswith('/results/') else
                2 if path.startswith('/heats/byid/') else 3)
        return kind, path

    for path, response in sorted(resources.items(), key=resource_order):
        if path.startswith(('/entries/', '/results/')):
            kind, _, address = path[1:].partition('/')
            if not address or '/' in address:
                raise ValueError(f'Неверный адрес Live Info: {path}.')
            eid = event_by_address.get(address)
            if eid is None:
                raise ValueError(f'Неизвестная дистанция в ответе: {path}.')
            if not isinstance(response, dict) or _id(response.get('id')) != eid:
                raise ValueError(f'ID в {path} не совпадает с событием.')
            if kind == 'entries':
                for entry in _items(response.get('entries', []), f'{path}.entries'):
                    merge(eid, entry)
            else:
                result_official = _official(response.get('official'), response.get('status'))
                for group in _items(response.get('agegroups', []), f'{path}.agegroups'):
                    gid = _required_id(group.get('id'), f'{path}.agegroup.id')
                    category = agegroup_names.get(gid) or gid
                    for row in _items(group.get('results', []), f'{path}.results'):
                        merge(eid, row, result=True, rank_category=category)
                        if result_official is not None:
                            starts[(eid, _id(row['id']))]['official'] = result_official
        elif path.startswith('/heats/byid/'):
            hid = path[len('/heats/byid/'):]
            if hid not in heat_events or not isinstance(response, dict) or (
                    _id(response.get('id')) != hid or
                    _id(response.get('eventid')) != heat_events[hid]):
                raise ValueError(f'Несогласованные идентификаторы заплыва: {path}.')
            eid = heat_events[hid]
            heat_official = _official(response.get('official'), response.get('status'))
            for entry in _items(response.get('entries', []), f'{path}.entries'):
                merge(eid, entry, hid=hid)
                if heat_official is not None:
                    starts[(eid, _id(entry['id']))]['official'] = heat_official
            for row in _items(response.get('results', []), f'{path}.results'):
                merge(eid, row, hid=hid, result=True)
                if heat_official is not None:
                    starts[(eid, _id(row['id']))]['official'] = heat_official

    starts_out = []
    for (eid, rid), data in starts.items():
        record = data['record']
        relay = bool(events_raw[eid].get('isrelay'))
        roster = record.get('athletes')
        if relay:
            members = _items(roster, f'relay {rid}.athletes') if roster is not None else []
            ids = tuple(_required_id(item.get('id'), f'relay {rid}.athlete.id')
                        for item in sorted(members, key=lambda a: a.get('position', 0)))
        else:
            ids = (_required_id(record.get('athleteid'), f'event {eid}.athleteid'),)
        if len(set(ids)) != len(ids) or any(aid not in athlete_ids for aid in ids):
            raise ValueError(f'Недостоверный состав старта {rid}: неизвестный или повторный спортсмен.')
        lane = _optional_int(record.get('lane'), 'start.lane')
        if lane is not None and lane < 0:
            raise ValueError(f'Отрицательная дорожка у старта {rid}.')
        result_value = _result_time(record.get('swimtime')) if data['result'] else None
        raw_status = _clock(record.get('status'))
        explicit_status = _RESULT_STATUS_CODES.get(raw_status, raw_status)
        qual = _id(record.get('qualcode')).upper()
        status = explicit_status or (qual if qual in _RESULT_STATUSES else None)
        disqualified = bool(status and status.upper() in _RESULT_STATUSES)
        raw_splits = record.get('splits') if data['result'] else None
        if raw_splits is not None and not isinstance(raw_splits, dict):
            raise ValueError(f'Некорректные отсечки у старта {rid}.')
        starts_out.append(Start(eventId=eid, athleteIds=tuple(athlete_links[i] for i in ids),
                                heatId=data['heat'],
                                lane=lane, result=None if disqualified else result_value,
                                recordedTime=result_value if disqualified else None,
                                status=status, resultId=rid if data['result'] else None,
                                points=_clock(record.get('points')) if data['result'] else None,
                                splits={_id(k): _id(v) for k, v in (raw_splits or {}).items()},
                                official=data['official'],
                                places=tuple(Place(place=n, category=c)
                                             for c, n in sorted(data['places'], key=lambda x: (x[0] or '', x[1]))),
                                relay=relay,
                                team=_clock(record.get('nametext') or record.get('clubtext')) if relay else None))
    if sum(len(s.athleteIds) for s in starts_out) > MAX_RACES or len(starts_out) > MAX_RACES:
        raise ValueError('Слишком много стартов Live Info.')

    dates = [session.date for session in sessions]
    if not dates:
        raise ValueError('Нет сессий Live Info.')
    pool_courses = {_id(s.get('course')) for s in globals_sessions.values()}
    # Splash's Live Info course is a native numeric pool-length code: 2=25m,
    # 1=50m in the observed implementation. Multiple codes are not a single pool.
    pool = ('25 метров' if pool_courses == {'2'} else
            '50 метров' if pool_courses == {'1'} else 'Не указан')
    return CompetitionSnapshot(
        meet=Meet(name=_id(globals_.get('name')), city=_id(globals_.get('city')),
                  date=_date_range(dates), pool=pool),
        clubs=clubs, athletes=athletes, sessions=sessions,
        events=events, heats=heats, starts=starts_out,
    )
