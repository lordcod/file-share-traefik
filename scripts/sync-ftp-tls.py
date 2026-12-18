#!/usr/bin/env python3
"""Copy the existing Traefik ACME certificate into private FTP TLS files.

Only the selected domain is read; the private key is never printed. This is
used to enable FTPS for *managed* FTP users while retaining existing Splash
legacy FTP connectivity.
"""

import argparse
import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path


def command(*args):
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=False)
    if result.returncode:
        raise RuntimeError(f"Certificate validation failed ({args[1]})")
    return result.stdout.strip()


def stage(destination, prefix, content):
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".pem", dir=destination)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        return Path(path)
    except BaseException:
        os.close(fd)
        Path(path).unlink(missing_ok=True)
        raise


def sync(acme, domain, destination):
    doc = json.loads(acme.read_text(encoding="utf-8"))
    matching = []
    for resolver in doc.values():
        if not isinstance(resolver, dict):
            continue
        for item in resolver.get("Certificates", []):
            names = item.get("domain", {})
            if domain not in {names.get("main"), *(names.get("sans") or [])}:
                continue
            matching.append(item)
    if len(matching) != 1:
        raise RuntimeError(f"Expected exactly one ACME certificate for {domain}; found {len(matching)}")

    cert = base64.b64decode(matching[0]["certificate"], validate=True)
    key = base64.b64decode(matching[0]["key"], validate=True)
    if not cert.startswith(b"-----BEGIN CERTIFICATE-----") or b"PRIVATE KEY" not in key[:80]:
        raise RuntimeError("Not a PEM TLS certificate/key pair")

    destination.mkdir(parents=True, mode=0o700, exist_ok=True)
    if destination.is_symlink():
        raise RuntimeError("Refusing symlinked destination")
    os.chmod(destination, 0o700)
    fullchain = destination / "fullchain.pem"
    private = destination / "privkey.pem"
    if fullchain.is_symlink() or private.is_symlink():
        raise RuntimeError("Refusing symlinked key files")
    staging_cert = stage(destination, ".cert-", cert)
    staging_key = stage(destination, ".key-", key)
    try:
        command("openssl", "x509", "-in", str(staging_cert), "-noout", "-checkend", "604800")
        command("openssl", "x509", "-in", str(staging_cert), "-noout", "-checkhost", domain)
        cert_key = command("openssl", "x509", "-in", str(staging_cert), "-pubkey", "-noout")
        key_key = command("openssl", "pkey", "-in", str(staging_key), "-pubout")
        if cert_key != key_key:
            raise RuntimeError("TLS private key does not match certificate")
        # Check the ACME material on every scheduled run, including when it
        # hasn't changed. Otherwise an unchanged expired cert looks healthy.
        if (fullchain.is_file() and private.is_file()
                and fullchain.read_bytes() == cert and private.read_bytes() == key):
            os.chmod(fullchain, 0o600)
            os.chmod(private, 0o600)
            return False
        staging_cert.replace(fullchain)
        staging_key.replace(private)
        os.chmod(fullchain, 0o600)
        os.chmod(private, 0o600)
        return True
    finally:
        staging_cert.unlink(missing_ok=True)
        staging_key.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acme", type=Path, default=Path("/opt/traefik/acme.json"))
    parser.add_argument("--domain", default="panel.swimtab.ru")
    parser.add_argument("--destination", type=Path, default=Path("private/ftp-tls"))
    parser.add_argument("--reload-ftp", action="store_true", help="Restart FTP only when certificate changes")
    args = parser.parse_args()
    changed = sync(args.acme, args.domain, args.destination)
    if changed and args.reload_ftp:
        subprocess.run(["docker", "compose", "restart", "ftp"], check=True)
    print("FTPS certificate updated" if changed else "FTPS certificate already current")


if __name__ == "__main__":
    main()
