"""Versioned, source-independent competition snapshot.

The public page reads these entities, never an XML/ZIP export. A relay result
is one start referencing its explicitly listed athletes, not four results.
"""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_ATHLETES = 10000
MAX_RACES = 80000


class Entity(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class Meet(Entity):
    name: str
    city: str = ''
    date: str
    pool: str


class Club(Entity):
    id: str
    name: str


class Athlete(Entity):
    id: str
    clubId: str
    last: str
    first: str
    year: int | None = None


class Session(Entity):
    id: str
    date: date
    day: str
    num: int
    time: str | None = None


class Event(Entity):
    id: str
    sessionId: str
    num: int
    name: str
    gender: str
    time: str | None = None
    round: str | None = None
    status: int | None = None
    official: bool | None = None


class Heat(Entity):
    id: str
    eventId: str
    num: int
    time: str | None = None
    status: int | None = None


class Place(Entity):
    place: int
    category: str | None = None


class Start(Entity):
    eventId: str
    athleteIds: tuple[str, ...]
    heatId: str | None = None
    lane: int | None = Field(default=None, ge=0)
    result: str | None = None
    recordedTime: str | None = None
    status: str | None = None
    places: tuple[Place, ...] = ()
    team: str | None = None
    resultId: str | None = None
    relay: bool = False
    points: str | None = None
    splits: dict[str, str] = Field(default_factory=dict)
    official: bool | None = None


class StandingsRow(Entity):
    name: str
    place: int | None = None
    points: int | None = None
    medals: tuple[int, int, int] | None = None


class Standings(Entity):
    name: str
    category: str
    kind: Literal['points', 'medals']
    rows: tuple[StandingsRow, ...]


class Record(Entity):
    name: str
    athlete: str
    club: str = ''
    result: str
    date: str = ''
    meet: str = ''


class CompetitionSnapshot(Entity):
    schemaVersion: Literal[1] = 1
    meet: Meet
    clubs: tuple[Club, ...]
    athletes: tuple[Athlete, ...] = Field(min_length=1, max_length=MAX_ATHLETES)
    sessions: tuple[Session, ...] = Field(min_length=1)
    events: tuple[Event, ...] = Field(min_length=1)
    heats: tuple[Heat, ...]
    starts: tuple[Start, ...] = Field(max_length=MAX_RACES)
    standings: tuple[Standings, ...] = ()
    records: tuple[Record, ...] = ()

    @model_validator(mode='after')
    def validate_references(self):
        def index(records):
            indexed = {record.id: record for record in records}
            if len(indexed) != len(records):
                raise ValueError('Повторяющийся идентификатор в данных соревнования.')
            return indexed

        clubs = index(self.clubs)
        athletes = index(self.athletes)
        sessions = index(self.sessions)
        events = index(self.events)
        heats = index(self.heats)
        if any(athlete.clubId not in clubs for athlete in self.athletes):
            raise ValueError('У спортсмена отсутствует команда в модели.')
        if any(event.sessionId not in sessions for event in self.events):
            raise ValueError('У дистанции отсутствует сессия в модели.')
        if any(heat.eventId not in events for heat in self.heats):
            raise ValueError('У заплыва отсутствует дистанция в модели.')
        count = 0
        for start in self.starts:
            if start.eventId not in events or any(a not in athletes for a in start.athleteIds):
                raise ValueError('Ссылка на неизвестную дистанцию или спортсмена.')
            if len(set(start.athleteIds)) != len(start.athleteIds):
                raise ValueError('Спортсмен повторяется в составе одного старта.')
            if not start.relay and len(start.athleteIds) != 1:
                raise ValueError('Индивидуальный старт должен иметь одного спортсмена.')
            if start.heatId is not None and (
                start.heatId not in heats or heats[start.heatId].eventId != start.eventId
            ):
                raise ValueError('Заплыв не относится к дистанции старта.')
            count += len(start.athleteIds)
            if count > MAX_RACES:
                raise ValueError('Слишком много стартов спортсменов.')
        return self

    def summary(self):
        sessions = {session.id: session for session in self.sessions}
        events = {event.id: event for event in self.events}
        heats = {heat.id: heat for heat in self.heats}
        races = results = heat_times = missing_heat = missing_lane = missing_time = 0
        for start in self.starts:
            count = len(start.athleteIds)
            event = events[start.eventId]
            heat = heats.get(start.heatId)
            session = sessions[event.sessionId]
            races += count
            results += bool(start.result or start.status)
            heat_times += count * bool(heat and heat.time)
            missing_heat += count * (heat is None)
            missing_lane += count * (start.lane is None)
            missing_time += count * (not ((heat.time if heat else None) or event.time or session.time))
        warnings = []
        for label, count in (
            ('Нет распределения по заплывам', missing_heat),
            ('Не указаны дорожки', missing_lane),
            ('Время не указано', missing_time),
            ('Не указан год рождения', sum(a.year is None for a in self.athletes)),
            ('Неполное имя спортсмена', sum(not a.first or not a.last for a in self.athletes)),
            ('Эстафеты без состава', sum(s.relay and not s.athleteIds for s in self.starts)),
        ):
            if count:
                warnings.append(f'{label}: {count}')
        return {'name': self.meet.name, 'city': self.meet.city, 'dates': self.meet.date,
                'athletes': len(self.athletes), 'races': races, 'events': len(self.events),
                'results': results, 'result_records': sum(s.resultId is not None for s in self.starts),
                'relay_starts': sum(s.relay for s in self.starts),
                'heat_times': heat_times, 'warnings': warnings}
