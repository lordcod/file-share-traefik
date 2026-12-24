"""Render a local production athlete-page fixture for browser smoke tests.

No FTP folders, server APIs or real competition files are touched.
Run from the repository root with the backend dependencies installed.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.athlete_pages import build_html, parse_lenex  # noqa: E402


def main():
    fixture = ROOT / 'backend/tests/fixtures/meet.lef'
    dataset, _ = parse_lenex(fixture.read_bytes(), fixture.name)
    output = ROOT / 'desk/.review/athletes-production.html'
    output.parent.mkdir(exist_ok=True, parents=True)
    output.write_bytes(build_html(dataset, '2026/GNP/01'))
    print(output)


if __name__ == '__main__':
    main()
