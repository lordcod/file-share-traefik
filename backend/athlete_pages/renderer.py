"""Jinja2 renderer for the standalone, production athletes.html page."""

import base64
from functools import lru_cache
from importlib.resources import files
from urllib.parse import quote

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape
from .model import CompetitionSnapshot

_PACKAGE = 'backend.athlete_pages'
_JINJA = Environment(
    loader=PackageLoader(_PACKAGE, 'templates'),
    autoescape=select_autoescape(['html', 'j2']),
    undefined=StrictUndefined,
    auto_reload=False,
)
_JINJA.policies['json.dumps_kwargs'] = {'ensure_ascii': False, 'separators': (',', ':')}


@lru_cache(maxsize=1)
def _assets():
    base = files(_PACKAGE).joinpath('assets')
    css = base.joinpath('athletes.css').read_text(encoding='utf-8')
    script = base.joinpath('athletes.js').read_text(encoding='utf-8')
    logo = base.joinpath('swimtab-horizontal.svg').read_bytes()
    logo_uri = 'data:image/svg+xml;base64,' + base64.b64encode(logo).decode('ascii')
    return css, script, logo_uri


def build_html(snapshot: CompetitionSnapshot, publication_id):
    """Render a complete HTML document; no demo assets or text replacement.

    Jinja autoescapes metadata and ``tojson`` safely serializes athlete content.
    Trusted styles and scripts are inlined so only athletes.html is published.
    """
    parts = publication_id.split('/')
    if len(parts) != 3 or not (parts[0].isdigit() and len(parts[0]) == 4):
        raise ValueError('Неверный путь соревнования.')
    source_url = ('https://swimtab.ru/' + '/'.join(quote(part, safe='') for part in parts)
                  + '/index.html')
    css, script, logo_src = _assets()
    dataset = snapshot.model_dump(mode='json')
    html = _JINJA.get_template('athletes.html.j2').render(
        meet=dataset['meet'], athlete_count=len(snapshot.athletes), dataset=dataset,
        source_url=source_url, logo_src=logo_src, styles=css, script=script,
    )
    return html.encode('utf-8')
