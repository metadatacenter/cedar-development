"""Check an idle serving copy before transfer or activation, without opening any database for write.

A case-insensitive source can store two catalog acronyms in one directory. Only --source
allows this and emits the exact catalog paths for a file-list transfer. The destination
must have the actual spelling of every path component. Also run the manifest and deep checks.
"""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys


def read(path):
    return closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True))


def inspect(root, source=False):
    root = Path(root).resolve(strict=True)
    names, aliases, seen = {}, [], set()

    def check(key):
        path = root
        for part in key.split('/'):
            if not part or part in ('.', '..') or '\\' in part or not part.isprintable():
                raise ValueError(f'Unsafe catalog path {key!r}')
            if path not in names:
                names[path] = set(os.listdir(path))
            exact = part in names[path]
            path = path / part
            if path.is_symlink():
                raise ValueError(f'Symlink in serving path {key}')
            if not exact:
                if not source or not path.exists():
                    raise ValueError(f'Missing or differently spelled path {key}')
                aliases.append(key)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f'Missing or empty file {key}')
        stat = path.stat()
        ident = stat.st_dev, stat.st_ino
        if ident in seen:
            raise ValueError(f'Two catalog paths resolve to the same file at {key}')
        seen.add(ident)
        for suffix in ('-wal', '-journal', '-shm'):
            if os.path.lexists(str(path) + suffix):
                raise ValueError(f'SQLite sidecar present at {key}{suffix}')
        return path

    catalog, index = check('catalog.sqlite'), check('search-index.sqlite')
    with read(catalog) as db:
        paths = [row[0] for row in db.execute('SELECT file_path FROM snapshot ORDER BY file_path')]
        if not paths:
            raise ValueError('Empty snapshot inventory')
        for key in paths:
            if not isinstance(key, str) or not key.startswith('snapshots/') or not key.endswith('.sqlite'):
                raise ValueError(f'Unexpected snapshot path {key!r}')
            check(key)
        if db.execute('''SELECT 1 FROM version_tag t WHERE NOT EXISTS (
            SELECT 1 FROM snapshot s WHERE s.source_system=t.source_system AND s.acronym=t.acronym
            AND s.version_id=t.version_id) LIMIT 1''').fetchone():
            raise ValueError('A tag points to an unknown snapshot')
        selected = sorted(db.execute("SELECT source_system, acronym, version_id FROM version_tag WHERE tag='latest'"))
    with read(index) as db:
        indexed = sorted(db.execute('SELECT source_system, acronym, version_id FROM indexed_snapshot'))
    if not selected or selected != indexed:
        raise ValueError('The latest selections and search index differ or are empty')
    return paths, len(selected), len(set(aliases))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('store', type=Path)
    parser.add_argument('--source', action='store_true', help='emit catalog file list, allowing source spelling aliases')
    args = parser.parse_args()
    try:
        paths, count, aliases = inspect(args.store, args.source)
    except (ValueError, OSError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        return 1
    if args.source:
        for key in paths:
            print(key)
    print(f'{len(paths)} snapshots, {count} selections, {aliases} paths with spelling differences', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
