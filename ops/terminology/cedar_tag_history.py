"""Record and check moves of a catalog's version tags.

The terminology server's TagHistory class writes the same version_tag_event table. Keep the columns equal.
A script that moves a tag records the move in the same transaction. The first recorded move creates the
table, so a catalog without one stays readable. Its existing tags have no recorded history.
"""
from datetime import datetime, timezone
import re

from cedar_catalog_freshness import bioportal_only, has_source_system

TABLE = 'version_tag_event'
COLUMNS = ('id', 'source_system', 'acronym', 'tag', 'previous_version_id', 'version_id', 'reason', 'recorded_at')
INSTANT = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z')


def record(con, key, previous, current, reason):
    """Append the move of key, a (source system, acronym, tag) tuple. Equal versions are not a move."""
    if previous == current:
        return
    if not con.in_transaction:
        raise ValueError('A tag move and its history must share a transaction')
    con.execute(f"""CREATE TABLE IF NOT EXISTS main.{TABLE} (
            id                  INTEGER PRIMARY KEY,
            source_system       TEXT NOT NULL,
            acronym             TEXT NOT NULL,
            tag                 TEXT NOT NULL,
            previous_version_id TEXT,
            version_id          TEXT,
            reason              TEXT NOT NULL,
            recorded_at         TEXT NOT NULL,
            CHECK (previous_version_id IS NOT version_id)
          )""")
    now = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    con.execute(f'INSERT INTO main.{TABLE} ({",".join(COLUMNS[1:])}) VALUES(?,?,?,?,?,?,?)',
                (*key, previous, current, reason, now))


def move_latest(con, acronym, version, reason):
    """Move a BioPortal source's existing latest tag. The caller commits, or rolls back on an exception."""
    if not con.in_transaction:
        con.execute('BEGIN IMMEDIATE')
    where = ' WHERE ' + bioportal_only(con, 'version_tag') + "acronym=? AND tag='latest'"
    held = con.execute('SELECT version_id FROM version_tag' + where, (acronym,)).fetchall()
    if len(held) != 1:
        raise ValueError('Missing BioPortal latest tag: ' + acronym)
    con.execute('UPDATE version_tag SET version_id=?' + where, (version, acronym))
    record(con, ('bioportal', acronym, 'latest'), held[0][0], version, reason)


def events(con):
    """Every recorded move as a dictionary, oldest first."""
    if not con.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
        return []
    return [dict(zip(COLUMNS, row)) for row in con.execute(
        f'SELECT {",".join(COLUMNS)} FROM main.{TABLE} ORDER BY id')]


def tags(con):
    """The version each tag names, by source system, acronym and tag."""
    system = 'source_system' if has_source_system(con, 'version_tag') else "'bioportal'"
    return {tuple(row[:3]): row[3] for row in con.execute(
        f'SELECT {system},acronym,tag,version_id FROM main.version_tag')}


def added_events(before, after):
    """Moves recorded since the baseline, given both histories. The baseline's own must be unchanged."""
    if after[:len(before)] != before:
        raise ValueError('Recorded tag history changed')
    added = after[len(before):]
    for event in added:
        if not INSTANT.fullmatch(str(event['recorded_at'])):
            raise ValueError('Invalid tag history timestamp: ' + event['acronym'])
    return added


def require_explained(before, after):
    """Require the moves recorded since the baseline to turn its tags into the candidate's."""
    held = tags(before)
    for event in added_events(events(before), events(after)):
        key = event['source_system'], event['acronym'], event['tag']
        if held.get(key) != event['previous_version_id']:
            raise ValueError('Tag history does not continue from the held version: ' + ':'.join(key))
        held[key] = event['version_id']
    current = tags(after)
    for key in sorted(held.keys() | current.keys()):
        if held.get(key) != current.get(key):
            raise ValueError('Tag moved without recorded history: ' + ':'.join(key))
