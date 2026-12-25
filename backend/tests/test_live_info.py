"""Read-only Live Info normalization: IDs, session membership and relay starts."""

from copy import deepcopy
import hashlib

import pytest

from backend.athlete_pages.live_info import ConflictingHeatAssignment, normalize_live_info
from backend.athlete_pages.model import CompetitionSnapshot


def stable_id(raw):
    return 'a-' + hashlib.sha256(f'lenex|{raw}'.encode()).hexdigest()[:18]


def sample_resources():
    return {
        '/globals': {
            'buildnr': 86148, 'name': 'Проверочный старт', 'city': 'Тестовый город',
            'course': '2', 'ismulticourse': False, 'sessions': [
                {'number': 1, 'date': '2026-12-27', 'time': '10:00', 'course': '2',
                 'lanemin': 1, 'lanemax': 6, 'name': 'Утро'},
                {'number': 2, 'date': '2026-12-28', 'time': '11:00', 'course': '2',
                 'lanemin': 1, 'lanemax': 6, 'name': 'День'},
            ]},
        '/clubs': [{'id': '31', 'name': 'Команда'}],
        '/athletes': [
            {'id': str(i), 'clubid': '31', 'firstname': f'Имя{i}', 'lastname': 'Фамилия',
             'birthdate': '2014-03-03'} for i in range(1, 6)
        ],
        '/agegroups': {'buildnr': 86148, 'lastupdate': '2026-12-25T12:00:00',
                       '501': {'id': '501', 'name': '12 лет'},
                       '502': {'id': '502', 'name': 'Юниоры'}},
        '/events': {
            'buildnr': 86148, 'lastupdate': '2026-12-25T12:00:00',
            '9001': {'id': '9001', 'eid': 'CODE-A', 'number': 1, 'gender': '2',
                     'stroke': '1', 'distance': '50m', 'round': '1', 'isrelay': False,
                     'heats': [{'id': '101', 'code': '2', 'status': 2,
                                'heatinfo': {'key': 'H', 'code': '2', 'time': '10:24'}}]},
            '9002': {'id': '9002', 'eid': 'CODE-B', 'number': 2, 'gender': '3',
                     'stroke': '1', 'distance': '4 x 50m', 'round': '1', 'isrelay': True,
                     'heats': [{'id': '102', 'code': '1', 'status': 2,
                                'heatinfo': {'key': 'H', 'code': '1', 'time': '11:05'}}]},
        },
        '/events/bysession': {
            'buildnr': 86148, 'sessions': [
                {'id': '701', 'number': 1, 'day': 1, 'date': '2026-12-27',
                 'events': [{'id': '9001', 'status': 2, 'heats': [{'id': '101'}]}]},
                {'id': '702', 'number': 2, 'day': 2, 'date': '2026-12-28',
                 'events': [{'id': '9002', 'status': 2, 'heats': [{'id': '102'}]}]},
            ],
        },
        '/entries/1': {'id': '9001', 'status': 2, 'entries': [
            {'id': '500', 'athleteid': '1', 'clubid': '31', 'entrytime': '31.00',
             'nametext': 'Фамилия Имя1', 'uniqueid': 1}]},
        '/entries/CODE-B': {'id': '9002', 'status': 2, 'entries': [
            {'id': '600', 'clubid': '31', 'teamnumber': 1, 'nametext': 'Состав А',
             'athletes': [{'id': str(i), 'position': i, 'fullname': f'Имя{i}'}
                          for i in (2, 3, 4, 5)]}]},
        '/results/9001': {'id': '9001', 'status': 5, 'agegroups': [
            {'id': '501', 'results': [{'id': '500', 'athleteid': '1', 'heatid': '101',
                                       'swimtime': '30.03', 'place': 1, 'lane': 3,
                                       'qualcode': 'Q', 'info': 'optional', 'points': '500',
                                       'splits': {'25': '14.30  (14.30)'}}]},
            {'id': '501', 'results': [{'id': '500', 'athleteid': '1', 'heatid': '101',
                                       'swimtime': '30.03', 'place': 1, 'lane': 3}]},
            {'id': '502', 'results': [{'id': '500', 'athleteid': '1', 'heatid': '101',
                                       'swimtime': '30.03', 'place': 3, 'lane': 3}]},
        ]},
        '/results/2': {'id': '9002', 'status': 2, 'agegroups': []},
        '/heats/byid/101': {'id': '101', 'eventid': '9001', 'status': 5,
                            'time': '10:24', 'code': '2', 'entries': [
                                {'id': '500', 'athleteid': '1', 'lane': 3}],
                            'results': []},
        '/heats/byid/102': {'id': '102', 'eventid': '9002', 'status': 2,
                            'time': '11:05', 'code': '1', 'entries': [
                                {'id': '600', 'lane': 4, 'nametext': 'Состав А',
                                 'athletes': [{'id': str(i), 'position': i}
                                              for i in (2, 3, 4, 5)]}],
                            'results': []},
        '/pointscores': [],
        '/medals': {'buildnr': 86148, 'categories': []},
        '/records': [],
    }


def test_normalizes_real_live_info_shape_and_deduplicates_rankings():
    snapshot = normalize_live_info(sample_resources())
    assert isinstance(snapshot, CompetitionSnapshot)
    assert snapshot.meet.date == '27.12–28.12.2026'
    assert snapshot.meet.pool == '25 метров'
    assert [(s.id, s.num) for s in snapshot.sessions] == [('701', 1), ('702', 2)]
    assert [(e.id, e.sessionId, e.num) for e in snapshot.events] == [
        ('9001', '701', 1), ('9002', '702', 2)]
    assert snapshot.events[0].name == '50 м вольный стиль'
    assert snapshot.events[1].name == '4×50 м вольный стиль'
    assert snapshot.events[0].round == 'TIM'
    assert (snapshot.events[0].status, snapshot.events[0].official) == (2, None)
    assert [(h.id, h.eventId, h.num, h.time) for h in snapshot.heats] == [
        ('101', '9001', 2, '10:24'), ('102', '9002', 1, '11:05')]
    assert [h.status for h in snapshot.heats] == [5, 2]
    assert len(snapshot.starts) == 2
    individual, relay = snapshot.starts
    assert (individual.athleteIds, individual.heatId, individual.lane, individual.result,
            individual.resultId) == ((stable_id('1'),), '101', 3, '30.03', '500')
    assert {(p.category, p.place) for p in individual.places} == {
        ('12 лет', 1), ('Юниоры', 3)}
    assert individual.status is None  # Qualification 'Q' is not a result status.
    assert (individual.points, individual.splits, individual.official) == (
        '500', {'25': '14.30  (14.30)'}, True)
    assert (relay.relay, relay.athleteIds, relay.heatId, relay.lane,
            relay.team) == (True, tuple(stable_id(str(i)) for i in (2, 3, 4, 5)),
                            '102', 4, 'Состав А')
    assert relay.official is None
    assert {person.id for person in snapshot.athletes} == {
        stable_id(str(i)) for i in range(1, 6)}
    assert snapshot.summary()['races'] == 5


def test_relay_without_explicit_roster_is_not_invented():
    source = sample_resources()
    source['/entries/CODE-B']['entries'][0].pop('athletes')
    source['/heats/byid/102']['entries'][0].pop('athletes')
    snapshot = normalize_live_info(source)
    relay = next(start for start in snapshot.starts if start.relay)
    assert relay.athleteIds == ()
    assert 'Эстафеты без состава: 1' in snapshot.summary()['warnings']


def test_year_only_projection_is_backward_compatible():
    source = sample_resources()
    original = normalize_live_info(source)
    for athlete in source['/athletes']:
        athlete['birthyear'] = int(athlete.pop('birthdate')[:4])
    assert normalize_live_info(source) == original
    source['/athletes'][0]['birthdate'] = '2013-01-01'
    with pytest.raises(ValueError):
        normalize_live_info(source)


def test_qualcode_and_nonstandard_event_gender_are_not_fabricated():
    source = sample_resources()
    source['/events']['9001']['gender'] = '12'
    source['/results/9001']['agegroups'][0]['results'][0]['qualcode'] = 'DSQ'
    snapshot = normalize_live_info(source)
    assert snapshot.events[0].gender == 'Участники'
    assert snapshot.starts[0].status == 'DSQ'
    assert snapshot.starts[0].result is None
    assert snapshot.starts[0].recordedTime == '30.03'


def test_official_boolean_is_explicit_and_partial_heat_is_unofficial():
    source = sample_resources()
    source['/events/bysession']['sessions'][0]['events'][0]['official'] = False
    source['/heats/byid/101']['status'] = 4
    source['/results/9001']['status'] = 4
    snapshot = normalize_live_info(source)
    assert snapshot.events[0].official is False
    assert snapshot.heats[0].status == 4
    assert snapshot.starts[0].official is False


@pytest.mark.parametrize(('raw', 'normalized'), [
    ('2', 'DSQ'), ('3', 'DNS'), ('6', 'WDR'), ('0', None),
    ('CUSTOM', 'CUSTOM'),
])
def test_native_entry_status_is_preserved_or_mapped_when_verified(raw, normalized):
    source = sample_resources()
    source['/entries/1']['entries'][0]['status'] = raw
    snapshot = normalize_live_info(source)
    assert snapshot.starts[0].status == normalized


def add_conflicting_heat(source):
    """The same start appears in two otherwise valid direct heat responses."""
    source['/events']['9001']['heats'].append({'id': '103', 'code': '3'})
    source['/events/bysession']['sessions'][0]['events'][0]['heats'].append({'id': '103'})
    source['/heats/byid/103'] = {
        'id': '103', 'eventid': '9001', 'status': 2, 'entries': [
            {'id': '500', 'athleteid': '1', 'lane': 3}], 'results': []}


@pytest.mark.parametrize('number', [68, '68'])
def test_event_result_assignment_overrides_duplicate_heat_entries(number):
    source = sample_resources()
    source['/events']['9001']['number'] = number
    source['/entries/68'] = source.pop('/entries/1')
    add_conflicting_heat(source)
    before = deepcopy(source)
    snapshot = normalize_live_info(source)
    individual = next(s for s in snapshot.starts if not s.relay)
    assert (individual.heatId, individual.lane, individual.result, individual.official) == (
        '101', 3, '30.03', True)
    assert len(snapshot.starts) == 2
    assert {(p.category, p.place) for p in individual.places} == {('12 лет', 1), ('Юниоры', 3)}
    assert source == before


def event_68_duplicate_entries():
    """Sanitized reproduction: two heat views repeat four IDs/lane pairs.

    Event entries specify neither heat nor lane; event results are empty.
    """
    source = sample_resources()
    source['/events']['9001']['number'] = 68
    source['/events']['9001']['heats'][0]['code'] = '1'
    add_conflicting_heat(source)
    source['/events']['9001']['heats'][1]['code'] = '2'
    source['/entries/68'] = source.pop('/entries/1')
    source['/results/68'] = source.pop('/results/9001')
    source['/results/68']['agegroups'] = []
    rows = [{'id': str(500+i), 'athleteid': str(i), 'clubid': '31'} for i in range(1, 5)]
    source['/entries/68']['entries'] = deepcopy(rows)
    for hid in ('101', '103'):
        source[f'/heats/byid/{hid}']['status'] = 2
        source[f'/heats/byid/{hid}']['entries'] = [
            dict(row, lane=i) for i, row in enumerate(rows, 1)]
    return source


def test_four_ambiguous_starts_event_68_keep_entries_and_other_event():
    source = event_68_duplicate_entries()
    before = deepcopy(source)
    snapshot = normalize_live_info(source)
    individuals = [s for s in snapshot.starts if not s.relay]
    assert len(individuals) == 4
    assert {s.athleteIds for s in individuals} == {(stable_id(str(i)),) for i in range(1, 5)}
    assert all(s.heatId is None and s.lane is None and s.result is None
               and s.resultId is None and s.official is None for s in individuals)
    relay = next(s for s in snapshot.starts if s.relay)
    assert (relay.heatId, relay.lane, len(relay.athleteIds)) == ('102', 4, 4)
    assert snapshot.summary()['races'] == 8
    assert 'Нет распределения по заплывам: 4' in snapshot.summary()['warnings']
    assert 'Не указаны дорожки: 4' in snapshot.summary()['warnings']
    assert source == before
    # Reverse response arrival and record order independently.
    reversed_source = dict(reversed(list(deepcopy(source).items())))
    for path in ('/entries/68', '/heats/byid/101', '/heats/byid/103'):
        reversed_source[path]['entries'].reverse()
    assert normalize_live_info(reversed_source) == snapshot


def test_consistent_explicit_event_entry_assignment_overrides_duplicate_views():
    source = event_68_duplicate_entries()
    source['/entries/68']['entries'][0].update(heatid='103', lane=4)
    # Selected heat view reports a different lane: do not choose either.
    snapshot = normalize_live_info(source)
    first = next(s for s in snapshot.starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane) == ('103', None)
    source['/entries/68']['entries'][0]['lane'] = 1
    first = next(s for s in normalize_live_info(source).starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane) == ('103', 1)


def test_unique_direct_result_overrides_duplicate_entry_views():
    source = event_68_duplicate_entries()
    source['/heats/byid/103']['results'] = [
        {'id': '501', 'athleteid': '1', 'lane': 5, 'swimtime': '30.03', 'place': 1}]
    first = next(s for s in normalize_live_info(source).starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane, first.result, first.resultId) == ('103', 5, '30.03', '501')
    assert [(p.category, p.place) for p in first.places] == [(None, 1)]


def test_conflicting_result_heats_keep_only_agreed_result_fields():
    source = event_68_duplicate_entries()
    row = {'id': '501', 'athleteid': '1', 'swimtime': '30.03', 'lane': 1,
           'place': 2, 'status': '2', 'points': '500', 'splits': {'25': '14.30'}}
    source['/results/68']['agegroups'] = [
        {'id': '501', 'results': [dict(row, heatid='101'), dict(row, heatid='103')]},
        {'id': '502', 'results': [dict(row, heatid='101', place=3)]}]
    snapshot = normalize_live_info(source)
    first = next(s for s in snapshot.starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane, first.result, first.recordedTime, first.status) == (
        None, None, None, '30.03', 'DSQ')
    assert {(p.category, p.place) for p in first.places} == {('12 лет', 2), ('Юниоры', 3)}
    assert first.points == '500'
    assert first.splits == {'25': '14.30'}
    # Contradictory time, rank, points and split cannot win by row order.
    source['/results/68']['agegroups'][0]['results'][1].update(
        swimtime='31.03', place=4, points='600', splits={'25': '15.30'})
    conflicted = normalize_live_info(source)
    first = next(s for s in conflicted.starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane, first.result, first.recordedTime, first.status) == (
        None, None, None, None, 'DSQ')
    assert first.points is None and first.splits == {}
    assert [(p.category, p.place) for p in first.places] == [('Юниоры', 3)]
    source['/results/68']['agegroups'].reverse()
    for group in source['/results/68']['agegroups']:
        group['results'].reverse()
    assert normalize_live_info(source) == conflicted


def test_conflicting_explicit_result_status_does_not_publish_valid_time():
    source = event_68_duplicate_entries()
    source['/heats/byid/101']['results'] = [
        {'id': '501', 'athleteid': '1', 'swimtime': '30.03', 'status': '0', 'place': 1}]
    source['/heats/byid/103']['results'] = [
        {'id': '501', 'athleteid': '1', 'swimtime': '30.03', 'status': '2', 'place': 1}]
    first = next(s for s in normalize_live_info(source).starts if s.athleteIds == (stable_id('1'),))
    assert (first.heatId, first.lane, first.status, first.result, first.recordedTime) == (
        None, None, None, None, None)
    assert not first.places


@pytest.mark.parametrize('number', [True, 68.5, '68.5', 'not-an-integer'])
def test_invalid_programme_number_is_rejected_before_conflict_reporting(number):
    source = sample_resources()
    source['/events']['9001']['number'] = number
    add_conflicting_heat(source)
    with pytest.raises(ValueError, match='Некорректный номер программы') as raised:
        normalize_live_info(source)
    assert not isinstance(raised.value, ConflictingHeatAssignment)


@pytest.mark.parametrize('heatid', [0, '0', None, ''])
@pytest.mark.parametrize(('raw_status', 'expected_status'), [('6', 'WDR'), ('0', None)])
def test_unassigned_heat_does_not_reject_unscheduled_start(heatid, raw_status, expected_status):
    source = sample_resources()
    source['/entries/1']['entries'].append({'id': '700', 'athleteid': '2', 'clubid': '31',
                                             'status': raw_status, 'heatid': heatid, 'lane': 0})
    snapshot = normalize_live_info(source)
    start = next(s for s in snapshot.starts if s.athleteIds == (stable_id('2'),))
    assert start.heatId is None
    assert start.lane == 0
    assert start.status == expected_status


@pytest.mark.parametrize('heatid', [0, '0'])
def test_zero_heat_does_not_erase_assignment_from_other_resources(heatid):
    source = sample_resources()
    source['/entries/1']['entries'][0].update(heatid=heatid)
    source['/heats/byid/101']['entries'][0].update(heatid=heatid)
    snapshot = normalize_live_info(source)
    assert snapshot.starts[0].heatId == '101'


@pytest.mark.parametrize('path', ['/entries/1', '/heats/byid/101'])
def test_unknown_positive_heat_is_still_rejected(path):
    source = sample_resources()
    source[path]['entries'][0].update(heatid='999')
    with pytest.raises(ValueError, match='Заплыв 999 не относится к дистанции'):
        normalize_live_info(source)


@pytest.mark.parametrize('mutate', [
    lambda data: data['/events']['9001'].update(id='9999'),
    lambda data: data['/results/9001'].update(id='9002'),
    lambda data: data['/heats/byid/101'].update(eventid='9002'),
    lambda data: data['/events/bysession']['sessions'][0]['events'].clear(),
    lambda data: data['/events/bysession']['sessions'][1]['events'].append({'id': '9001'}),
    lambda data: data['/events']['9002']['heats'][0].update(id='101'),
    lambda data: data['/entries/CODE-B']['entries'][0]['athletes'][0].update(id='999'),
    lambda data: data['/events']['9002'].update(number=1),
])
def test_rejects_inconsistent_ids_without_guessing(mutate):
    data = sample_resources()
    mutate(data)
    with pytest.raises(ValueError):
        normalize_live_info(data)


def test_missing_endpoint_is_not_silently_treated_as_empty():
    data = sample_resources()
    del data['/heats/byid/101']
    with pytest.raises(ValueError, match='Не получен заплыв'):
        normalize_live_info(data)
    data = sample_resources()
    del data['/results/2']
    with pytest.raises(ValueError, match='Отсутствует полный ответ'):
        normalize_live_info(data)


def test_source_objects_unchanged():
    data = sample_resources()
    before = deepcopy(data)
    normalize_live_info(data)
    assert data == before


def test_response_arrival_order_does_not_change_snapshot():
    data = sample_resources()
    assert normalize_live_info(data) == normalize_live_info(dict(reversed(list(data.items()))))
