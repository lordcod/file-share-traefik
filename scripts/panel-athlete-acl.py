#!/usr/bin/env python3
"""Grant the unprivileged Panel API access to publication directories only.

Dry-run by default; take a getfacl backup of the directories before --apply.
Never changes permissions on existing Splash protocol files.
"""
import argparse
from pathlib import Path
import re
import subprocess


def directory(path):
    return not path.is_symlink() and path.is_dir() and not path.name.startswith(('.', '_'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('data'))
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if args.root.is_symlink() or not args.root.is_dir():
        parser.error('FTP root must be an existing directory, not a symlink.')
    root = args.root.resolve()
    parents = [root]
    competitions = []
    for year in root.iterdir():
        if not directory(year) or not re.fullmatch(r'\d{4}', year.name):
            continue
        parents.append(year)
        for series in year.iterdir():
            if not directory(series):
                continue
            parents.append(series)
            for competition in series.iterdir():
                if directory(competition):
                    competitions.append(competition)
    if args.apply:
        for path in parents:
            subprocess.run(['setfacl', '-m', 'u:10001:r-x,d:u:10001:rwx', str(path)], check=True)
        for path in competitions:
            subprocess.run(['setfacl', '-m', 'u:10001:rwx', str(path)], check=True)
    print(f"{'Applied' if args.apply else 'Dry-run'}: {len(parents)} parent directories, "
          f"{len(competitions)} competition directories")


if __name__ == '__main__':
    main()
