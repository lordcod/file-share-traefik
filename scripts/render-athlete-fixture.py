"""Render a local production athlete-page fixture for browser smoke tests.

No FTP folders, server APIs or real competition files are touched.
Run from the repository root with the backend dependencies installed.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.athlete_pages import build_html, parse_lenex  # noqa: E402
from backend.athlete_pages.model import Athlete, CompetitionSnapshot, Start  # noqa: E402


def main():
    fixture = ROOT / 'backend/tests/fixtures/meet.lef'
    dataset, _ = parse_lenex(fixture.read_bytes(), fixture.name)
    output = ROOT / 'desk/.review/athletes-production.html'
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_bytes(build_html(dataset, '2026/GNP/01'))
    print(output)
    # Maximum supported athlete count and athlete-start count.
    # Every name is synthetic; this file is never deployed.
    athletes = tuple(Athlete(id=f'a-test-{i:05d}', clubId=dataset.clubs[0].id,
                             last=f'Тестовый{i:05d}', first='Спортсмен',
                             year=2013) for i in range(10000))
    starts = tuple(Start(eventId=dataset.events[i % len(dataset.events)].id,
                         athleteIds=(athlete.id,)) for athlete in athletes for i in range(8))
    large = CompetitionSnapshot(meet=dataset.meet, clubs=dataset.clubs,
                                athletes=athletes, sessions=dataset.sessions,
                                events=dataset.events, heats=dataset.heats, starts=starts)
    page = build_html(large, '2026/GNP/01')
    assert len(page) < 32 * 1024 * 1024
    (output.parent / 'athletes-large.html').write_bytes(page)
    print(f'Large fixture: 10000 athletes, 80000 starts, {len(page) / 1024 / 1024:.2f} MiB')


if __name__ == '__main__':
    main()
