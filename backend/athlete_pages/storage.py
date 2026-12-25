"""Atomic single-file publication in an existing Splash FTP directory."""

import os
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import secrets
from threading import RLock
from urllib.parse import quote

_WRITE_LOCK = RLock()

def publication_location(root, publication_id):
    parts = publication_id.split('/')
    if len(parts) != 3 or not re.fullmatch(r'\d{4}', parts[0]):
        raise ValueError('Неверный путь соревнования.')
    if any(not p or p.startswith('.') or len(p) > 255 or '/' in p or '\\' in p
           or any(ord(char) < 32 or ord(char) == 127 for char in p) for p in parts):
        raise ValueError('Неверный путь соревнования.')
    folder = Path(root)
    for part in parts:
        folder = folder / part
        if folder.is_symlink():
            raise ValueError('Недопустимый путь публикации.')
    return folder


def _atomic_write(folder, filename, content):
    if len(content) > 32 * 1024 * 1024:
        raise ValueError('Сформированная публикация слишком большая.')
    temp = folder / ('.athletes-' + secrets.token_hex(12) + '.tmp')
    try:
        with temp.open('xb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, folder / filename)
    finally:
        temp.unlink(missing_ok=True)


def _checked_folder(root, publication_id):
    folder = publication_location(root, publication_id)
    if not folder.is_dir() or not (folder / 'index.html').is_file() or (folder / 'index.html').is_symlink():
        raise ValueError('Папка протоколов соревнования недоступна.')
    return folder


def write_page(root, publication_id, page):
    with _WRITE_LOCK:
        _atomic_write(_checked_folder(root, publication_id), 'athletes.html', page)
    return '/' + '/'.join(quote(part, safe='') for part in publication_id.split('/')) + '/athletes.html'


def read_publication(root, publication_id):
    path = publication_location(root, publication_id) / 'athletes.json'
    if not path.is_file() or path.is_symlink():
        return None
    with path.open('rb') as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError('Сохранённая модель слишком большая.')
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get('source') not in ('lenex', 'live-info') or not isinstance(result.get('revision'), str):
        raise ValueError('Некорректная сохранённая модель.')
    return result


def refresh_page(root, publication_id, *, apply=False):
    """Re-render an existing generated page without changing its published data.

    The caller must hold the same database write transaction used by publication
    operations, including when running this from a separate maintenance process.
    Legacy pages with no JSON are intentionally left to the legacy migration.
    """
    from .model import CompetitionSnapshot
    from .renderer import build_html

    with _WRITE_LOCK:
        folder = _checked_folder(root, publication_id)
        page = folder / 'athletes.html'
        if not page.is_file() or page.is_symlink():
            raise ValueError('Нет существующей страницы «Мой старт».')
        with page.open('rb') as stream:
            previous = stream.read(32 * 1024 * 1024 + 1)
        if (len(previous) > 32 * 1024 * 1024
                or b'SwimTab athlete search and start lists' not in previous
                or b'id="swimtab-data"' not in previous):
            raise ValueError('Это не распознанная страница «Мой старт».')
        stored = read_publication(root, publication_id)
        if stored is None:
            raise ValueError('Нет нормализованной модели; требуется миграция старой страницы.')
        snapshot = CompetitionSnapshot.model_validate(stored['snapshot'])
        # Refuse to refresh from inconsistent or corrupted stored data.
        encoded = json.dumps(stored['snapshot'], ensure_ascii=False,
                             separators=(',', ':'), sort_keys=True).encode('utf-8')
        revision = hashlib.sha256(stored['source'].encode() + b'\0' + encoded).hexdigest()
        if revision != stored['revision']:
            raise ValueError('Контрольная сумма сохранённой модели не совпадает.')
        rendered = build_html(snapshot, publication_id)
        changed = rendered != previous
        if changed and apply:
            _atomic_write(folder, 'athletes.html', rendered)
        return {'changed': changed, 'revision': revision, 'source': stored['source'],
                'athletes': len(snapshot.athletes), 'starts': len(snapshot.starts)}


def publish_snapshot(root, publication_id, snapshot, source):
    """Both adapters commit the same public model. Live changes replace JSON only.

    The HTML is a standalone fallback; a legacy publication is upgraded on its
    first structured update. A failed data write never destroys previous JSON.
    Caller serializes source switches and token operations in the database.
    """
    from .renderer import build_html
    if source not in ('lenex', 'live-info'):
        raise ValueError('Неизвестный источник данных.')
    data = snapshot.model_dump(mode='json')
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    revision = hashlib.sha256(source.encode() + b'\0' + encoded).hexdigest()
    with _WRITE_LOCK:
        folder = _checked_folder(root, publication_id)
        previous = read_publication(root, publication_id)
        page = folder / 'athletes.html'
        path = '/' + '/'.join(quote(part, safe='') for part in publication_id.split('/')) + '/athletes.html'
        if previous and previous['revision'] == revision and page.is_file() and not page.is_symlink():
            return path, previous, False
        envelope = {'revision': revision, 'updatedAt': datetime.now(timezone.utc).isoformat(),
                    'source': source, 'snapshot': data}
        body = json.dumps(envelope, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(body) > 32 * 1024 * 1024:
            raise ValueError('Сформированная модель слишком большая.')
        if source == 'lenex' or not previous or not page.is_file() or page.is_symlink():
            _atomic_write(folder, 'athletes.html', build_html(snapshot, publication_id))
        _atomic_write(folder, 'athletes.json', body)
        return path, envelope, True
