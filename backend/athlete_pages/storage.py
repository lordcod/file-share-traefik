"""Atomic single-file publication in an existing Splash FTP directory."""

import os
from pathlib import Path
import re
import secrets
from threading import Lock
from urllib.parse import quote

_WRITE_LOCK = Lock()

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


def write_page(root, publication_id, page):
    if len(page) > 32 * 1024 * 1024:
        raise ValueError('Сформированная страница слишком большая.')
    with _WRITE_LOCK:
        folder = publication_location(root, publication_id)
        # A generator must not create folders for competitions that disappeared
        # between catalog validation and writing the page.
        if not folder.is_dir() or not (folder / 'index.html').is_file():
            raise ValueError('Папка протоколов соревнования недоступна.')
        path = folder / 'athletes.html'
        temp = folder / ('.athletes-' + secrets.token_hex(12) + '.tmp')
        try:
            with temp.open('xb') as stream:
                stream.write(page)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return '/' + '/'.join(quote(part, safe='') for part in publication_id.split('/')) + '/athletes.html'
