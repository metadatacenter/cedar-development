#!/usr/bin/env python3
"""Paired, read-only lookups of every production constraint target on two terminology servers.

The input is the atomic-target matrix that `cedar_usage_matrix.py` writes: one row per distinct
(kind, acronym, target) lookup that stored templates, elements and fields perform. Each row is
resolved the way the legacy editors resolve it, on the old and the new server:

  class     class detail, and term membership in the single-target constraint
  branch    class detail of the branch root, and a constrained empty search
  ontology  ontology detail, and a constrained empty search
  valueSet  a constrained empty search

Each row is then classified. `regression` means the old server answered and the new one did not,
which needs review. `improvement` means the reverse. `bothFail` means the lookup already fails on
the old server, which predates the new one and needs source or artifact-owner evidence rather than
a guessed replacement identifier. `unavailable` means one server could not answer a check that
the other did answer, so the two were never compared. A provider failure on the old server can hide
a regression, so such a row needs review and a later rerun. Neither server is treated as canonical: a difference is a finding
to classify, not an acceptance criterion. Keys are read into headers only and never stored.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def request(base, key, path, body=None):
    url = base.rstrip('/') + path
    req = urllib.request.Request(url, headers={'Authorization': 'apiKey ' + key,
        'Accept': 'application/json', 'Content-Type': 'application/json', 'User-Agent': 'curl/8.7.1'},
        data=None if body is None else json.dumps(body).encode())
    started = time.monotonic()
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=90) as response:
                return {'status': response.status, 'response': json.load(response),
                        'seconds': round(time.monotonic() - started, 3)}
        except urllib.error.HTTPError as error:
            # A gateway timeout or overload is retried; a refusal is an answer.
            if error.code in (502, 503, 504) and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return {'status': error.code, 'error': error.read().decode(errors='replace')[:500],
                    'seconds': round(time.monotonic() - started, 3)}
        except (OSError, ValueError) as error:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            return {'status': None, 'error': type(error).__name__ + ': ' + str(error)[:300],
                    'seconds': round(time.monotonic() - started, 3)}


def quote(value):
    return urllib.parse.quote(value, safe='')


def probes(row):
    """The (name, path, body, check) lookups for one matrix row."""
    kind, acronym, target, vc = row['kind'], row['acronym'], row['target'], row['valueConstraints']
    search = {'valueConstraints': vc, 'inputText': '', 'limit': 10, 'offset': 0}
    def found(result):
        return result['status'] == 200
    def detail_is_target(result):
        return found(result) and result['response'].get('@id') == target
    def member(result):
        return found(result) and result['response'].get('status') == 'passed'
    def nonempty(result):
        return found(result) and bool(result['response'].get('collection'))
    if kind == 'class':
        return [('detail', f'/bioportal/ontologies/{quote(acronym)}/classes/{quote(target)}', None, detail_is_target),
                ('membership', '/bioportal/validate-term', {'termIri': target, 'valueConstraints': vc}, member)]
    if kind == 'branch':
        return [('detail', f'/bioportal/ontologies/{quote(acronym)}/classes/{quote(target)}', None, detail_is_target),
                ('search', '/bioportal/integrated-search', search, found)]
    if kind == 'ontology':
        return [('detail', f'/bioportal/ontologies/{quote(acronym)}', None, found),
                ('search', '/bioportal/integrated-search', search, nonempty)]
    if kind == 'valueSet':
        return [('search', '/bioportal/integrated-search', search, nonempty)]
    return []


def summary(result):
    response = result.get('response')
    out = {'status': result['status'], 'seconds': result['seconds']}
    if isinstance(response, dict):
        for key in ('@id', 'prefLabel', 'status', 'totalCount'):
            if key in response:
                out[key] = response[key]
        if isinstance(response.get('collection'), list):
            out['returned'] = len(response['collection'])
    if 'error' in result:
        out['error'] = result['error']
    return out


def unanswered(result):
    """A server error or no response, after retries: the server said nothing about the target."""
    # A membership answer replaces the HTTP status with its verdict string, which is an answer.
    status = result.get('status', 0) if result is not None else 0
    return status is None or (isinstance(status, int) and status >= 500)


def classify(checks):
    old = all(c['oldPass'] for c in checks)
    new = all(c['newPass'] for c in checks)
    if old and new:
        return 'pass'
    # A failure both servers share is the provider's on both sides and still compares like with like.
    if any(unanswered(c.get('old')) != unanswered(c.get('new')) for c in checks):
        return 'unavailable'
    if old:
        return 'regression'
    if new:
        return 'improvement'
    # Mixed partial answers on both sides are kept apart from a lookup that fails throughout.
    if any(c['newPass'] and not c['oldPass'] for c in checks) and any(c['oldPass'] and not c['newPass'] for c in checks):
        return 'mixed'
    return 'bothFail'


def sample(rows, limit):
    """All rows, or a deterministic subset of each large collection's value sets."""
    if limit is None:
        return rows
    kept, by_collection = [], {}
    for row in rows:
        if row['kind'] == 'valueSet':
            by_collection.setdefault(row['acronym'], []).append(row)
        else:
            kept.append(row)
    for collection, members in by_collection.items():
        if len(members) <= limit:
            kept.extend(members)
            continue
        # Every value set more than one artifact uses, then a hash-ordered spread of the rest.
        shared = [r for r in members if r['nArtifacts'] > 1]
        rest = sorted((r for r in members if r['nArtifacts'] <= 1),
                      key=lambda r: hashlib.sha256(r['target'].encode()).hexdigest())
        kept.extend(shared + rest[:max(0, limit - len(shared))])
    return kept


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--matrix', type=Path, required=True, help='JSONL from cedar_usage_matrix.py --out')
    parser.add_argument('--old-url', default='https://terminology.metadatacenter.org')
    parser.add_argument('--new-url', default='https://terminology.staging.metadatacenter.org')
    parser.add_argument('--old-key', type=Path, default=Path.home() / '.cedar-prod-martin-key')
    parser.add_argument('--new-key', type=Path, default=Path.home() / '.cedar-staging-martin-key')
    parser.add_argument('--output', type=Path, required=True, help='New JSONL report; an existing file is refused')
    parser.add_argument('--kinds', default='class,branch,ontology,valueSet')
    parser.add_argument('--value-set-sample', type=int,
                        help='Test at most this many value sets per collection (all shared ones, then a fixed spread)')
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    if args.output.exists():
        sys.exit(f'{args.output} exists; write a new report rather than replacing evidence')
    keys = [p.expanduser().read_text().strip() for p in (args.old_key, args.new_key)]
    kinds = set(args.kinds.split(','))
    rows = [json.loads(line) for line in args.matrix.open() if line.strip()]
    rows = sample([r for r in rows if r['kind'] in kinds and r['acronym']], args.value_set_sample)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def run(row):
        checks = []
        for name, path, body, check in probes(row):
            old = request(args.old_url, keys[0], path, body)
            new = request(args.new_url, keys[1], path, body)
            checks.append({'check': name, 'path': path, 'oldPass': check(old), 'newPass': check(new),
                           'old': summary(old), 'new': summary(new)})
        return {'kind': row['kind'], 'acronym': row['acronym'], 'target': row['target'],
                'name': row.get('name'), 'nArtifacts': row['nArtifacts'], 'seenIn': row['seenIn'],
                'example': row.get('example'), 'verdict': classify(checks), 'checks': checks}

    counts, started = {}, time.monotonic()
    with args.output.open('x') as out, ThreadPoolExecutor(max_workers=args.workers) as pool:
        out.write(json.dumps({'header': {'startedUtc': datetime.now(timezone.utc).isoformat(),
            'oldUrl': args.old_url, 'newUrl': args.new_url, 'matrix': str(args.matrix),
            'matrixSha256': hashlib.sha256(args.matrix.read_bytes()).hexdigest(),
            'rows': len(rows), 'valueSetSample': args.value_set_sample}}) + '\n')
        for done, record in enumerate(pool.map(run, rows), 1):
            out.write(json.dumps(record) + '\n')
            out.flush()
            key = (record['kind'], record['verdict'])
            counts[key] = counts.get(key, 0) + 1
            if done % 200 == 0 or done == len(rows):
                print(f'{done}/{len(rows)} rows, {time.monotonic() - started:.0f}s: '
                      + ', '.join(f'{k}/{v}={n}' for (k, v), n in sorted(counts.items())), flush=True)
        out.write(json.dumps({'footer': {'finishedUtc': datetime.now(timezone.utc).isoformat(),
            'counts': {f'{k}/{v}': n for (k, v), n in sorted(counts.items())}}}) + '\n')
    regressions = sum(n for (k, v), n in counts.items() if v in ('regression', 'mixed', 'unavailable'))
    print(f'{regressions} rows need review (regression, mixed or unavailable)')
    sys.exit(1 if regressions else 0)


if __name__ == '__main__':
    main()
