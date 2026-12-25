"""Validated LENEX decoding and normalized athlete schedule extraction."""

import base64
import binascii
import hashlib
from collections import defaultdict
from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile
from .lenex_compat import decode_competition
from .model import (Athlete, Club, CompetitionSnapshot, Event, Heat, Meet, Place,
                    Session, Start, MAX_ATHLETES, MAX_RACES)

MAX_SOURCE_BYTES = 15 * 1024 * 1024
MAX_XML_BYTES = 24 * 1024 * 1024
_MONTHS = ('', 'января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля',
           'августа', 'сентября', 'октября', 'ноября', 'декабря')
_DAYS = ('понедельник', 'вторник', 'среда', 'четверг', 'пятница', 'суббота', 'воскресенье')
_STROKES = {'FREE': 'вольный стиль', 'BACK': 'на спине', 'BREAST': 'брасс',
            'FLY': 'баттерфляй', 'MEDLEY': 'комплексное плавание',
            'SURFACE': 'плавание в ластах', 'BIFINS': 'плавание в классических ластах',
            'APNEA': 'ныряние в длину', 'IMMERSION': 'плавание под водой'}
_GENDERS = {'F': 'Девушки', 'M': 'Юноши', 'X': 'Смешанная'}


def _value(field):
    return str(getattr(field, 'value', field) or '')


def _day(date):
    return f'{date.day} {_MONTHS[date.month]}, {_DAYS[date.weekday()]}'


def _clock(time):
    return time.strftime('%H:%M:%S' if time.second else '%H:%M') if time else None


def _result_time(swimtime):
    if swimtime is None or getattr(swimtime, 'attrib', None):
        return None
    centiseconds = round(swimtime.as_duration() * 100)
    if centiseconds <= 0:
        return None
    minutes, remainder = divmod(centiseconds, 6000)
    hours, minute = divmod(minutes, 60)
    second, fraction = divmod(remainder, 100)
    second_part = f'{second:02d}.{fraction:02d}'
    if hours:
        return f'{hours}:{minute:02d}:{second_part}'
    return f'{minutes}:{second_part}' if minutes else f'{second}.{fraction:02d}'


def _event_name(event):
    style = event.swimstyle
    stroke = _value(style.stroke)
    title = (style.name or '').strip() or _STROKES.get(stroke, stroke.lower())
    relay = f'{style.relaycount}×' if style.relaycount > 1 else ''
    return f'{relay}{style.distance} м {title}'


def _start_record(event_id, event_heats, entry, result, rankings, athlete_ids, team=None, relay=False):
    heat_id = result.heatid if result is not None and result.heatid is not None else (
        entry.heatid if entry is not None else None)
    heat = event_heats.get(heat_id)
    status = _value(result.status if result is not None else entry.status if entry is not None else None)
    lane = result.lane if result is not None and result.lane is not None else (
        entry.lane if entry is not None else None)
    measured = _result_time(result.swimtime) if result is not None else None
    finish = measured if status not in {'DNS', 'DNF', 'DSQ', 'SICK', 'WDR'} else None
    return Start(eventId=str(event_id), heatId=heat.id if heat else None,
                 athleteIds=tuple(athlete_ids), lane=lane if lane is not None and lane >= 0 else None,
                 result=finish, recordedTime=measured if finish is None else None, status=status or None,
                 places=tuple(rankings.get((event_id, result.resultid), ())) if result else (),
                 resultId=str(result.resultid) if result else None, team=team, relay=relay)


def _paired_records(person):
    """Keep every result; combine only unambiguous entry/result pairs."""
    entries, results = defaultdict(list), defaultdict(list)
    for entry in person.entries:
        entries[entry.eventid].append(entry)
    for result in person.results:
        results[result.eventid].append(result)
    for eventid in dict.fromkeys([*entries, *results]):
        pending = list(entries[eventid])
        completed = results[eventid]
        for result in completed:
            matches = [entry for entry in pending
                       if result.heatid is not None and result.lane is not None
                       and entry.heatid == result.heatid and entry.lane == result.lane]
            if len(matches) == 1:
                entry = matches[0]
            elif len(pending) == 1 and len(completed) == 1:
                entry = pending[0]
            else:
                entry = None
            if entry is not None:
                pending.remove(entry)
            yield eventid, entry, result
        for entry in pending:
            yield eventid, entry, None


def _xml_bytes(content, filename):
    if len(content) > MAX_SOURCE_BYTES:
        raise ValueError('Файл LENEX слишком большой (максимум 15 МБ).')
    if not re.search(r'\.(lef|lxf|xml)$', filename, re.IGNORECASE):
        raise ValueError('Выберите файл LENEX с расширением .lef, .lxf или .xml.')
    if filename.lower().endswith('.lxf'):
        try:
            with ZipFile(BytesIO(content)) as archive:
                files = [item for item in archive.infolist() if not item.is_dir()]
                entries = [item for item in files if item.filename.lower().endswith(('.lef', '.xml'))]
                if len(files) > 16 or len(entries) != 1:
                    raise ValueError('Архив LENEX должен содержать один файл .lef или .xml.')
                item = entries[0]
                if item.file_size > MAX_XML_BYTES or item.file_size < 1:
                    raise ValueError('Распакованный LENEX слишком большой или пуст.')
                with archive.open(item) as source:
                    xml = source.read(MAX_XML_BYTES + 1)
        except (BadZipFile, OSError, RuntimeError) as exc:
            raise ValueError('Не удалось прочитать архив LENEX (.lxf).') from exc
    else:
        xml = content
    if not xml or len(xml) > MAX_XML_BYTES:
        raise ValueError('Файл LENEX пуст или слишком большой.')
    # XML entities and DTDs are never required for a meet export.
    if b'\x00' in xml or re.search(rb'<!\s*(?:DOCTYPE|ENTITY)\b', xml, re.IGNORECASE):
        raise ValueError('LENEX с DTD и XML-сущностями не поддерживается.')
    return xml


def parse_lenex(content, filename):
    """Ingest LENEX once and return a validated source-neutral snapshot."""
    xml = _xml_bytes(content, filename)
    try:
        data = decode_competition(xml)
    except Exception as exc:
        raise ValueError('Не удалось разобрать LENEX. Проверьте экспорт из Meet Manager.') from exc
    meet = data.meet
    if meet is None or not meet.sessions:
        raise ValueError('В LENEX нет соревнования с сессиями и дистанциями.')

    events = []
    event_heats = {}
    rankings = defaultdict(list)
    heats = []
    session_models = []
    sessions = sorted(meet.sessions, key=lambda s: (s.date, s.number))
    for i, session in enumerate(sessions):
        session_date = session.date.date()
        session_id = f's-{i}'
        session_models.append(Session(id=session_id, date=session_date, day=_day(session_date),
                                      num=session.number, time=_clock(session.daytime)))
        for event in sorted(session.events, key=lambda e: (e.number, e.eventid)):
            if event.eventid in event_heats:
                raise ValueError('В LENEX повторяется идентификатор дистанции. Проверьте файл.')
            event_id = str(event.eventid)
            events.append(Event(id=event_id, sessionId=session_id, num=event.number,
                                name=_event_name(event), gender=_GENDERS.get(_value(event.gender), 'Участники'),
                                time=_clock(event.daytime), round=_value(event.round) or None))
            models = [Heat(id=f'{event_id}:{h.heatid}', eventId=event_id,
                           num=h.number, time=_clock(h.daytime)) for h in event.heats]
            heats.extend(models)
            event_heats[event.eventid] = {h.heatid: model for h, model in zip(event.heats, models)}
            for group in event.agegroups:
                for ranking in group.rankings:
                    rankings[(event.eventid, ranking.result_id)].append(
                        Place(place=ranking.place, category=group.name or None))
    if not events:
        raise ValueError('В LENEX отсутствуют дистанции соревнования.')

    athletes, clubs, starts = [], [], []
    athlete_ids = {}
    for i, club in enumerate(meet.clubs):
        club_id = f'c-{i}'
        clubs.append(Club(id=club_id, name=club.name))
        for person in club.athletes:
            if len(athletes) >= MAX_ATHLETES:
                raise ValueError('LENEX содержит слишком много спортсменов.')
            if person.athleteid in athlete_ids:
                raise ValueError('В LENEX повторяется идентификатор спортсмена.')
            # Meet-scoped source ID, independent of club/name corrections.
            identity = f'lenex|{person.athleteid}'
            athlete_id = 'a-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:18]
            athletes.append(Athlete(id=athlete_id, clubId=club_id, last=person.lastname.strip(),
                                    first=person.firstname.strip(),
                                    year=person.birthdate.year if person.birthdate else None))
            athlete_ids[person.athleteid] = athlete_id
            for eventid, entry, result in _paired_records(person):
                if eventid not in event_heats:
                    raise ValueError('Старт относится к отсутствующей дистанции LENEX.')
                starts.append(_start_record(eventid, event_heats[eventid], entry, result,
                                            rankings, [athlete_id]))
                if len(starts) > MAX_RACES:
                    raise ValueError('LENEX содержит слишком много стартов.')

    # Resolve relay rosters against the entire meet, including mixed clubs.
    for club in meet.clubs:
        for relay in club.relays:
            label = relay.name or (f'{club.name} · № {relay.number}' if relay.number else club.name) or None
            for eventid, entry, result in _paired_records(relay):
                if eventid not in event_heats:
                    raise ValueError('Эстафета относится к отсутствующей дистанции LENEX.')
                positions = (result.relay_positions if result and result.relay_positions else
                             entry.relay_positions if entry else [])
                roster = list(dict.fromkeys(athlete_ids[p.athleteid] for p in positions
                                           if p.athleteid in athlete_ids))
                starts.append(_start_record(eventid, event_heats[eventid], entry, result,
                                            rankings, roster, team=label, relay=True))
                if len(starts) > MAX_RACES:
                    raise ValueError('LENEX содержит слишком много стартов.')
    if not athletes:
        raise ValueError('В LENEX не найдено спортсменов.')
    dates = sorted({s.date.date() for s in sessions})
    date_range = dates[0].strftime('%d.%m.%Y') if len(dates) == 1 else (
        dates[0].strftime('%d.%m') + '–' + dates[-1].strftime('%d.%m.%Y'))
    course = _value(meet.course)
    pool = '25 метров' if course == 'SCM' else '50 метров' if course == 'LCM' else 'Не указан'
    snapshot = CompetitionSnapshot(
        meet=Meet(name=meet.name, city=meet.city or '', date=date_range, pool=pool),
        clubs=clubs, athletes=athletes, sessions=session_models, events=events,
        heats=heats, starts=starts,
    )
    return snapshot, snapshot.summary()


def decode_request(filename, base64_content):
    if not isinstance(filename, str) or len(filename) > 220:
        raise ValueError('Неверное имя LENEX-файла.')
    if not isinstance(base64_content, str) or len(base64_content) > (MAX_SOURCE_BYTES + 2) * 4 // 3 + 16:
        raise ValueError('LENEX слишком большой.')
    try:
        content = base64.b64decode(base64_content, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError('Неверное содержимое LENEX-файла.') from exc
    return content
