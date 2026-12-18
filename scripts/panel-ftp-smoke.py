#!/usr/bin/env python3
"""Non-destructive smoke test for the existing unrestricted Splash FTP login.

Run inside the FTP container. Creates a uniquely named temporary dot-directory
under the publication root, exercises writes, and removes all test files.
Never prints credentials or reads existing published files.
"""

import io
import os
import uuid
from ftplib import FTP


def main() -> None:
    user = os.environ.get("FTP_USER")
    password = os.environ.get("FTP_PASSWORD")
    if not user or not password:
        raise RuntimeError("Legacy FTP account unavailable")

    temporary = ".swimtab-smoke-" + uuid.uuid4().hex[:12]
    file_a = f"{temporary}/original.txt"
    file_b = f"{temporary}/renamed.txt"
    payload = b"swimtab FTP smoke test\n"
    ftp = FTP()
    ftp.connect("127.0.0.1", 21, timeout=15)
    ftp.login(user, password)
    created = False
    try:
        ftp.mkd(temporary)
        created = True
        ftp.storbinary("STOR " + file_a, io.BytesIO(payload))
        ftp.storbinary("STOR " + file_a, io.BytesIO(payload + b"overwrite\n"))
        ftp.rename(file_a, file_b)
        chunks: list[bytes] = []
        ftp.retrbinary("RETR " + file_b, chunks.append)
        if b"".join(chunks) != payload + b"overwrite\n":
            raise RuntimeError("FTP returned unexpected file bytes")
        print("Legacy FTP: login, mkdir, create, overwrite, rename, read — OK")
    finally:
        if created:
            for name in (file_a, file_b):
                try:
                    ftp.delete(name)
                except Exception:
                    pass
            ftp.rmd(temporary)
        ftp.quit()
    print("Legacy FTP: cleanup — OK")


if __name__ == "__main__":
    main()
