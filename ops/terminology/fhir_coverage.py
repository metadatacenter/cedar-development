#!/usr/bin/env python3
"""Offline experiment on the pinned corpus. Test rule transport, never publish the probes."""
import argparse
import hashlib
import json
import re
import subprocess
import tarfile
import uuid
from collections import Counter
from pathlib import Path
from urllib.parse import quote, unquote

import fhir_corpus as corpus


def root_only_exclusion(compose):
    """A single inclusive branch minus its own root is a strict branch.

    Also permit other systems and explicit codes that cannot admit the removed root.
    """
    exclude = compose.get('exclude', [])
    if len(exclude) != 1 or len(exclude[0].get('concept', [])) != 1:
        return False
    system = exclude[0]['system']
    code = exclude[0]['concept'][0]['code']
    found = False
    for group in compose['include']:
        if group.get('valueSet') or group.get('version') or 'version' in exclude[0]:
            return False
        if group['system'] != system:
            continue
        if group.get('filter') == [dict(property='concept', op='is-a', value=code)]:
            found = True
        elif 'concept' not in group or any(c['code'] == code for c in group['concept']):
            return False
    return found


def gaps(compose):
    """Direct, open-world translation. Never inline a reference or expand an exclusion."""
    missing = set()
    if 'lockedDate' in compose or 'inactive' in compose:
        missing.add('date_or_inactive')
    for kind in ['include', 'exclude']:
        for g in compose.get(kind, []):
            if kind == 'exclude':
                # Direct mapping only. Count equivalent strict branches separately.
                missing.add('subtraction')
            if 'version' in g:
                missing.add('source_pin')
            if 'system' in g and not re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', g['system']):
                missing.add('relative_system')
            if g.get('valueSet'):
                missing.add('reference')
            if len(g.get('valueSet', [])) + bool(g.get('system')) > 1 or len(g.get('filter', [])) > 1:
                missing.add('intersection')
            for f in g.get('filter', []):
                if f['property'] == 'concept' and f['op'] in ('is-a', 'descendent-of'):
                    missing.add(f['op'])
                else:
                    missing.add('other_filter')
    return missing


def atoms(compose):
    """Normalize just the supported positive union. FHIR display and order are outside membership."""
    terms = {}
    for g in compose['include']:
        system = g['system']
        if 'filter' in g:
            assert len(g['filter']) == 1 and g['filter'][0]['op'] == 'is-a'
            terms['branch', system, g['filter'][0]['value']] = None
        elif 'concept' in g:
            for item in g['concept']:
                terms['class', system, item['code']] = item.get('display')
        else:
            terms['ontology', system, ''] = None
    return terms


def project(vs, fixture, mapping=None):
    # No production CodeSystem registry exists. Use a reversible test namespace unless
    # the caller supplied a locally verified acronym and class IRI. Never resolve a dummy IRI.
    values = []
    for (kind, system, code), label in atoms(vs['compose']).items():
        acronym = 'SYS' + hashlib.sha256(system.encode()).hexdigest()[:12]
        iri = 'urn:cedar:probe:' + acronym + ':' + quote(code, safe='')
        source = system
        if mapping:
            acronym, source, iri = mapping[system, code]
        item = dict(type=kind, sourceAcronym=acronym, sourceIri=source)
        if kind == 'ontology':
            item.update(sourceName=acronym, sourceUri=source)
        if kind == 'class':
            item.update(termType='class', termLabel=label or code, termIri=iri)
        if kind == 'branch':
            item.update(sourceName=acronym, termBaseIri=iri, termBaseLabel=code, termMaxDepth=0)
        values.append(item)
    identifier = vs['url'] + '|' + vs['version']
    return {**fixture, '@id': 'https://repo.metadatacenter.org/value-constraints/' +
            str(uuid.uuid5(uuid.NAMESPACE_URL, identifier)), 'schema:identifier': identifier,
            'schema:name': vs['name'], 'schema:description': vs['description'],
            'bibo:status': 'bibo:draft', 'pav:version': '0.0.1',
            '_valueConstraints': {'datatype': 'iri', 'values': values}}


def reverse(body):
    """Reconstruct FHIR membership rules from the test encoding alone."""
    groups = []
    for entry in body['_valueConstraints']['values']:
        system = entry['sourceIri']
        g = {'system': system}
        if entry['type'] != 'ontology':
            code = unquote((entry.get('termIri') or entry['termBaseIri']).rsplit(':', 1)[1])
            if entry['type'] == 'class':
                g['concept'] = [{'code': code}]
            else:
                assert entry['type'] == 'branch' and entry['termMaxDepth'] == 0
                g['filter'] = [{'property': 'concept', 'op': 'is-a', 'value': code}]
        groups.append(g)
    return dict(include=groups)


def bridge(home, out, probes):
    scripts = Path(__file__).resolve().parent
    jar, = (home / 'cedar-artifact-library/target').glob('*-jar-with-dependencies.jar')
    classes = home / 'cedar-model-validation-library/target/classes'
    dist = home / 'cedar-model-typescript-library/dist'
    commands = {'java': ['java', '-Xmx2g', '-cp', f'{classes}:{jar}', scripts / 'FhirCoverage.java'],
                'ts': ['node', scripts / 'fhir_coverage.cjs', dist]}
    inputs = out / 'probes.jsonl'
    inputs.write_bytes(b''.join(corpus.encode(x) for x in probes))
    results = {}
    for lang, command in commands.items():
        with inputs.open('rb') as src, (out / f'{lang}.jsonl').open('wb') as dst:
            subprocess.run(command, stdin=src, stdout=dst, check=True)
        returned = [json.loads(line) for line in (out / f'{lang}.jsonl').read_bytes().splitlines()]
        assert len(returned) == len(probes)
        results[lang] = returned
    return results


def packaged_sources(cache, snapshot):
    available = {}
    for key, package in corpus.read(snapshot / 'indexes/packages.json')['packages'].items():
        sources = set()
        with tarfile.open(corpus.archive(cache, package, True)) as tar:
            for member in tar:
                if re.fullmatch(r'package/CodeSystem-[^/]+\.json', member.name):
                    cs = json.load(tar.extractfile(member))
                    if cs['content'] == 'complete':
                        sources.add(cs['url'])
        available[key] = sources
    return available


def audit(home, out):
    cache = home / '.cedar/corpora/fhir'
    snapshot = Path(corpus.run('verify', home / 'cedar-test-artifacts/contracts/fhir', cache)['snapshot'])
    fixture = corpus.read(home / 'cedar-test-artifacts/contracts/value-constraints/definitions/branch.json')
    sources = packaged_sources(cache, snapshot)
    rows = [json.loads(l) for l in (snapshot / 'indexes/value-sets.jsonl').read_bytes().splitlines()]
    inputs = [corpus.read(snapshot / r['path']) for r in rows]
    records, candidates = [], []
    for row, value in zip(rows, inputs):
        c = value['compose']
        k = row['package']
        blockers = gaps(c)
        groups = c['include'] + c.get('exclude', [])
        systems = {g['system'] for g in groups if 'system' in g}
        available = sources[k] | sources['r5' if k == 'r5' else 'r4']
        info = dict(package=k, id=value['id'], canonical=value['url'], version=value['version'],
                    gaps=sorted(blockers), systems=sorted(systems), missing_packages=sorted(systems - available),
                    example_marker=bool(re.search('(^|-)examples?(-|$)', value['id'].lower())),
                    expansion='expansion' in value, root_only=root_only_exclusion(c),
                    governance=sorted(set(value) & {'publisher','contact','copyright','jurisdiction','experimental',
                         'immutable','purpose','author','reviewer','lastReviewDate','approvalDate'}),
                    semantic_version=bool(re.fullmatch(r'(0|[1-9][0-9]*)[.](0|[1-9][0-9]*)[.](0|[1-9][0-9]*)', value['version'])),
                    display_metadata=any('designation' in v or 'extension' in v for g in groups for v in g.get('concept',[])))
        records.append(info)
        if blockers <= {'is-a'}:
            info['shape'] = '+'.join(sorted({t[0] for t in atoms(c)}))
            candidates.append((info, value, project(value, fixture)))
    results = bridge(home, out, [p for _, _, p in candidates])
    for i, (info, value, probe) in enumerate(candidates):
        for lang, returned in results.items():
            result = returned[i]
            if 'error' in result:
                info[lang] = result['error']
            elif result['_valueConstraints'] != probe['_valueConstraints']:
                info[lang] = 'rule drift'
            elif atoms(reverse(result)).keys() != atoms(value['compose']).keys():
                info[lang] = 'membership drift'
            elif result.get('schema:identifier') != probe['schema:identifier']:
                info[lang] = 'identity drift'
            elif result != probe:
                info[lang] = 'other document drift'
            else:
                info[lang] = 'pass'
    (out / 'coverage.jsonl').write_bytes(b''.join(corpus.encode(r) for r in records))
    print('gaps', Counter(tuple(r['gaps']) for r in records))
    for lang in results:
        print(lang, Counter(r.get(lang, 'unprojected')[:100] for r in records).most_common(10))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    audit(corpus.HOME, args.output)
