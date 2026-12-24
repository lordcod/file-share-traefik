"""Validated LENEX decoding and normalized athlete schedule extraction."""

import base64
import binascii
import hashlib
from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile
import xml.etree.ElementTree as ET

from lenexpy.decoder.lef_decoder import decode_lef_bytes

MAX_SOURCE_BYTES = 15 * 1024 * 1024
MAX_XML_BYTES = 24 * 1024 * 1024
MAX_ATHLETES = 10000
MAX_RACES = 80000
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
    return time.strftime('%H:%M') if time else None


def _result_time(swimtime):
    if swimtime is None or getattr(swimtime, 'attrib', None):
        return None
    seconds = swimtime.as_duration()
    if seconds <= 0:
        return None
    minutes = int(seconds // 60)
    hours = int(minutes // 60)
    second_part = f'{seconds % 60:05.2f}'
    if hours:
        return f'{hours}:{minutes % 60:02d}:{second_part}'
    return f'{minutes}:{second_part}' if minutes else f'{seconds:0.2f}'


def _event_name(event):
    style = event.swimstyle
    stroke = _value(style.stroke)
    title = (style.name or '').strip() or _STROKES.get(stroke, stroke.lower())
    relay = f'{style.relaycount}×' if style.relaycount > 1 else ''
    return f'{relay}{style.distance} м {title}'


def _start_record(event_id, event_details, entry, result, rankings, team=None):
    session, event, heats = event_details
    heat_id = result.heatid if result is not None and result.heatid is not None else (
        entry.heatid if entry is not None else None)
    heat = heats.get(heat_id)
    clock = _clock((heat.daytime if heat else None) or event.daytime or session.daytime)
    time_type = ('heat' if heat and heat.daytime else 'event' if event.daytime
                 else 'session' if session.daytime else 'unknown')
    status = _value(result.status) if result is not None and result.status else ''
    lane = result.lane if result is not None and result.lane is not None else (
        entry.lane if entry is not None else None)
    finish = (_result_time(result.swimtime) if result is not None
              and status not in {'DNS', 'DNF', 'DSQ', 'SICK', 'WDR'} else None)
    return {'date': session.date.date().isoformat(), 'day': _day(session.date.date()),
            'num': event.number, 'name': _event_name(event), 'time': clock,
            'timeType': time_type, 'heat': heat.number if heat else None,
            'lane': lane, 'result': finish, 'status': status or None,
            'place': rankings.get((event_id, result.resultid)) if result else None,
            'team': team}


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
    if re.search(rb'<!\s*(?:DOCTYPE|ENTITY)\b', xml, re.IGNORECASE):
        raise ValueError('LENEX с DTD и XML-сущностями не поддерживается.')
    return xml


def parse_lenex(content, filename):
    """Return public dataset and verifiable summary using LenexPy models."""
    xml = _xml_bytes(content, filename)
    try:
        data = decode_lef_bytes(xml)
        # LenexPy consumes XML children in field declaration order and can
        # silently miss CLUBS or HEATS when their order differs across exports.
        has_missed_clubs = data.meet and not data.meet.clubs and b'<CLUBS' in xml.upper()
        has_missed_heats = data.meet and b'<HEATS' in xml.upper() and any(
            not event.heats for session in data.meet.sessions for event in session.events)
        if has_missed_clubs or has_missed_heats:
            tree = ET.fromstring(xml)
            for meet_element in tree.findall('.//MEETS/MEET'):
                clubs_element = meet_element.find('CLUBS')
                if clubs_element is not None:
                    meet_element.remove(clubs_element)
                    meet_element.insert(0, clubs_element)
            for event_element in tree.findall('.//EVENTS/EVENT'):
                heats_element = event_element.find('HEATS')
                swimstyle_element = event_element.find('SWIMSTYLE')
                if heats_element is not None and swimstyle_element is not None:
                    event_element.remove(heats_element)
                    event_element.insert(list(event_element).index(swimstyle_element), heats_element)
            data = decode_lef_bytes(ET.tostring(tree, encoding='utf-8'))
    except Exception as exc:
        raise ValueError('Не удалось разобрать LENEX. Проверьте экспорт из Meet Manager.') from exc
    meet = data.meet
    if meet is None or not meet.sessions:
        raise ValueError('В LENEX нет соревнования с сессиями и дистанциями.')

    events = {}
    rankings = {}
    program = []
    sessions = sorted(meet.sessions, key=lambda s: (s.date, s.number))
    for session in sessions:
        rows = []
        session_date = session.date.date()
        for event in sorted(session.events, key=lambda e: (e.number, e.eventid)):
            if event.eventid in events:
                raise ValueError('В LENEX повторяется идентификатор дистанции. Проверьте файл.')
            heats = {h.heatid: h for h in event.heats}
            events[event.eventid] = (session, event, heats)
            for group in event.agegroups:
                for ranking in group.rankings:
                    rankings[(event.eventid, ranking.result_id)] = ranking.place
            clock = _clock(event.daytime or session.daytime) or '—:—'
            rows.append([clock, event.number, _event_name(event),
                         _GENDERS.get(_value(event.gender), 'Участники')])
        if rows:
            program.append({'day': _day(session_date), 'rows': rows})
    if not events:
        raise ValueError('В LENEX отсутствуют дистанции соревнования.')

    athletes = []
    missing_heat = missing_lane = missing_time = ready_times = 0
    total_results = total_races = 0

    def add_start(athlete, race):
        nonlocal missing_heat, missing_lane, missing_time, ready_times, total_results, total_races
        athlete['races'].append(race)
        total_races += 1
        if total_races > MAX_RACES:
            raise ValueError('LENEX содержит слишком много стартов.')
        missing_heat += int(not race['heat'])
        missing_lane += int(not race['lane'])
        missing_time += int(not race['time'])
        ready_times += int(race['timeType'] == 'heat')
        total_results += int(bool(race['result'] or race['status']))

    for club in meet.clubs:
        club_athletes = {}
        for person in club.athletes:
            if len(athletes) >= MAX_ATHLETES:
                raise ValueError('LENEX содержит слишком много спортсменов.')
            identity = f'{club.name}|{person.athleteid}|{person.firstname}|{person.lastname}|{person.birthdate}'
            athlete_id = 'a-' + hashlib.sha256(identity.encode('utf-8')).hexdigest()[:18]
            athlete = {'id': athlete_id, 'last': person.lastname.strip(),
                       'first': person.firstname.strip(), 'year': person.birthdate.year,
                       'club': club.name, 'races': []}
            result_by_event = {r.eventid: r for r in person.results}
            entry_by_event = {entry.eventid: entry for entry in person.entries}
            for eventid in list(dict.fromkeys([*entry_by_event, *result_by_event])):
                if eventid not in events:
                    continue
                entry = entry_by_event.get(eventid)
                result = result_by_event.get(eventid)
                add_start(athlete, _start_record(eventid, events[eventid], entry, result, rankings))
            athletes.append(athlete)
            club_athletes[person.athleteid] = athlete

        # Team relays are represented independently from ATHLETE/ENTRIES in
        # LENEX. Only athletes explicitly named in RELAYPOSITIONS get a start.
        for relay in club.relays:
            relay_results = {result.eventid: result for result in relay.results}
            entries = {entry.eventid: entry for entry in relay.entries}
            label = relay.name or (f'{club.name} · № {relay.number}' if relay.number else club.name)
            for eventid in dict.fromkeys([*entries, *relay_results]):
                if eventid not in events:
                    continue
                entry = entries.get(eventid)
                result = relay_results.get(eventid)
                positions = (entry.relay_positions if entry and entry.relay_positions else
                             result.relay_positions if result else [])
                for position in positions:
                    if position.athleteid is None:
                        continue
                    athlete = club_athletes.get(position.athleteid)
                    if athlete is None:
                        continue
                    add_start(athlete, _start_record(eventid, events[eventid], entry, result,
                                                     rankings, team=label))
    if not athletes:
        raise ValueError('В LENEX не найдено спортсменов.')
    for athlete in athletes:
        athlete['races'].sort(key=lambda race: (race['date'], race['num'], race['heat'] or 0))
    dates = sorted({s.date.date() for s in sessions})
    date_range = dates[0].strftime('%d.%m.%Y') if len(dates) == 1 else (
        dates[0].strftime('%d.%m') + '–' + dates[-1].strftime('%d.%m.%Y'))
    course = _value(meet.course)
    pool = '25 метров' if course == 'SCM' else '50 метров' if course == 'LCM' else 'Не указан'
    dataset = {'meet': {'name': meet.name, 'date': date_range, 'city': meet.city,
                        'pool': pool, 'athletes': athletes}, 'program': program}
    warnings = []
    if missing_heat:
        warnings.append(f'Нет распределения по заплывам: {missing_heat}')
    if missing_lane:
        warnings.append(f'Не указаны дорожки: {missing_lane}')
    if missing_time:
        warnings.append(f'Время не указано: {missing_time}')
    return dataset, {'name': meet.name, 'city': meet.city, 'dates': date_range,
                     'athletes': len(athletes), 'races': total_races,
                     'events': len(events), 'results': total_results,
                     'heat_times': ready_times, 'warnings': warnings}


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
