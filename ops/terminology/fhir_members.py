"""Compare passed CEDAR rule projections with matched HL7 expansions and local ontology controls."""
from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
from urllib.parse import quote

import fhir_corpus as corpus
import fhir_coverage as coverage

EXPANSIONS = {
    'r4': 'ca55d11f29d972a9d4427307ee9b9c3f777653ad3f561dc571343aee30fbff40',
    'r5': 'f2fe00691fd8dfbe39193b46fb3988d8e128b6a37e1d654454de065ef675c32b',
}
# Explicit experiment mappings. These are hypotheses to test against the local catalog.
SYSTEMS = {
    'http://human-phenotype-ontology.org': ('HP', 'http://purl.obolibrary.org/obo/'),
    'http://www.sequenceontology.org': ('SO', 'http://purl.obolibrary.org/obo/'),
    'http://loinc.org': ('LOINC', 'http://purl.bioontology.org/ontology/LNC/'),
    'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl': ('NCIT', 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#'),
    'urn:oid:2.16.840.1.113883.3.26.1.1': ('NCIT', 'http://ncicb.nci.nih.gov/xml/owl/EVS/Thesaurus.owl#'),
    'http://dicom.nema.org/resources/ontology/DCM': ('DCM', 'http://dicom.nema.org/resources/ontology/DCM/'),
    'http://www.nlm.nih.gov/research/umls/rxnorm': ('RXNORM', 'http://purl.bioontology.org/ontology/RXNORM/'),
}


def resources(path, kind):
    with tarfile.open(path) as tar:
        for member in tar:
            if member.isfile() and re.fullmatch('package/' + kind + r'-[^/]+\.json', member.name):
                yield json.load(tar.extractfile(member))


def concepts_in(concepts):
    for item in concepts:
        yield item
        yield from concepts_in(item.get('concept', []))


def flagged(item):
    return any((q['code'] == 'notSelectable' and q.get('valueBoolean')) or
               (q['code'] == 'status' and q.get('valueCode') in {'retired', 'deprecated'})
               for q in item.get('property', []))


def readlines(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def rules(body):
    # Convert standalone operands to the evaluator's field representation. The isolated
    # provider below binds each acronym to one exact release within a single request.
    result = defaultdict(list)
    for item in body['_valueConstraints']['values']:
        name = item['sourceAcronym']
        if item['type'] == 'ontology':
            result['ontologies'].append(dict(acronym=name, uri=item['sourceUri'], name=name))
        elif item['type'] == 'class':
            result['classes'].append(dict(source=name, uri=item['termIri'], type='OntologyClass',
                                          prefLabel=item['termLabel']))
        else:
            assert item['type'] == 'branch'
            result['branches'].append(dict(acronym=name, uri=item['termBaseIri'], maxDepth=item['termMaxDepth'],
                                           source=name, name=item['termBaseLabel']))
    return result


def expansion_match(exp, systems):
    if exp is None:
        return 'no_paired_expansion'
    entries = exp.get('contains', [])
    params = exp.get('parameter', [])
    if (not entries or len(entries) != exp.get('total') or exp.get('offset', 0) or exp.get('extension')
            or any(p['name'] not in {'version', 'excludeNested', 'includeDesignations'} for p in params)
            or any('contains' in e or not e.get('system') or not e.get('code') for e in entries)):
        return 'incomplete_or_flagged'
    versions = {p.get('valueUri') for p in params if p['name'] == 'version'}
    if not systems or any(not cs.get('version') or cs['content'] != 'complete' or not cs.get('concept') or
                          cs['url'] + '|' + cs['version'] not in versions for cs in systems):
        return 'source_release_unconfirmed'
    return 'eligible'


def local_case(home, db, vs):
    sources, mapping, expected = {}, {}, set()
    for kind, system, code in coverage.atoms(vs['compose']):
        name, prefix = SYSTEMS[system]
        pin, file, iri = db.execute("""select version_id,file_path,iri from version_tag
          join snapshot using(acronym,version_id) join ontology_source using(acronym)
          where acronym=? and tag='latest'""", (name,)).fetchone()
        path = home / 'cedar-term' / file
        sources[name] = dict(name=name, pin=pin, path=str(path))
        target = prefix + (code.replace(':', '_') if name in {'SO', 'HP'} else code)
        mapping[system, code] = name, iri, target
        expected.add(target)
        if kind == 'branch':
            # Independent implementation of FHIR is-a using raw parent edges, including self.
            conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
            expected.update(r[0] for r in conn.execute("""with recursive tree(id) as
              (select id from concept where iri=? union select child_id from edge join tree on parent_id=tree.id)
              select iri from concept join tree using(id)""", (target,)))
            conn.close()
    return list(sources.values()), mapping, expected


def compare(home, out):
    cache = home / '.cedar/corpora/fhir'
    root = Path(corpus.run('verify', home / 'cedar-test-artifacts/contracts/fhir', cache)['snapshot'])
    specs = corpus.read(root / 'indexes/packages.json')['packages']
    systems, expansions = {}, {}
    for p, digest in EXPANSIONS.items():
        archive = out / (p + '-expansions.tgz')
        corpus.check(archive, corpus.sha(archive.read_bytes()), digest)
        systems[p] = {x['url']: x for x in resources(corpus.archive(cache, specs[p], True), 'CodeSystem')}
        expansions[p] = {(x['url'], x.get('version')): x['expansion'] for x in resources(archive, 'ValueSet')}
    requests, results, expected, flags = [], [], [], []
    paired = defaultdict(dict)
    records = readlines(out / 'coverage.jsonl')
    inputs = readlines(root / 'indexes/value-sets.jsonl')
    j = iter(readlines(out / 'java.jsonl'))
    t = iter(readlines(out / 'ts.jsonl'))
    local = []
    reasons = Counter()
    for r, item in zip(records, inputs, strict=True):
        assert (r['canonical'], r['version']) == (item['canonical'], item['version'])
        if 'shape' not in r:
            continue
        body, ts = next(j), next(t)
        if r['java'] != 'pass' or r['ts'] != 'pass':
            continue
        assert body == ts
        p = r['package']
        if r['shape'] in ('class', 'branch') and set(r['systems']) <= SYSTEMS.keys():
            local.append((r,corpus.read(root / item['path'])))
        if r['gaps'] or p not in expansions:
            continue
        exp = expansions[p].get((r['canonical'], r['version']))
        names = {e['sourceIri']: e['sourceAcronym'] for e in body['_valueConstraints']['values']}
        cs = [systems[p][s] for s in names] if names.keys() <= systems[p].keys() else []
        verdict = expansion_match(exp, cs)
        reasons[verdict] += 1
        if verdict != 'eligible':
            continue
        def iri(system, code):
            return 'urn:cedar:probe:' + names[system] + ':' + quote(code, safe='')
        sources = [dict(name=names[s['url']], pin=corpus.sha(corpus.encode(s)),
                        terms=sorted({iri(s['url'], c['code']) for c in concepts_in(s['concept'])})) for s in cs]
        flags.append({iri(s['url'], c['code']) for s in cs for c in concepts_in(s['concept']) if flagged(c)})
        members = {(e['system'], e['code']) for e in exp['contains']}
        paired[r['canonical']][p] = (corpus.read(root / item['path'])['compose'], members)
        expected.append({iri(s, c) for s, c in members})
        requests.append(dict(sources=sources, rules=rules(body)))
        results.append(dict(package=p, id=r['id'], lane='hl7', shape=r['shape']))
    print('Core flat expansion screen',reasons)
    print('Paired (same compose, same membership)', Counter(
        (pair['r4'][0] == pair['r5'][0], pair['r4'][1] == pair['r5'][1])
        for pair in paired.values() if len(pair) == 2))
    fixture = corpus.read(home / 'cedar-test-artifacts/contracts/value-constraints/definitions/branch.json')
    db = sqlite3.connect((home / 'cedar-term/catalog.sqlite').as_uri() + '?mode=ro',uri=True)
    probes = []
    for r, vs in local:
        sources, mapping, members = local_case(home, db, vs)
        probes.append(coverage.project(vs, fixture, mapping))
        requests.append(dict(sources=sources))
        expected.append(members)
        flags.append(set())
        results.append(dict(package=r['package'],id=r['id'],lane='local',shape=r['shape'],
                            pins={s['name']:s['pin'] for s in sources}))
    db.close()
    sub = out / 'local'
    sub.mkdir(exist_ok=True)
    restored = coverage.bridge(home, sub, probes)
    assert restored['java'] == restored['ts'] == probes
    for request, body in zip(requests[-len(probes):], restored['java'], strict=True):
        request['rules'] = rules(body)
    jar, = (home / 'cedar-terminology-server/cedar-terminology-server-application/target').glob('cedar-terminology-server-application-*.jar')
    run = subprocess.run(['java','-Xmx2g','-cp',jar,Path(__file__).with_name('FhirMembers.java')],
                         input=b''.join(corpus.encode(q) for q in requests),stdout=subprocess.PIPE,check=True)
    for result, oracle, flagged_codes, line in zip(results, expected, flags, run.stdout.splitlines(), strict=True):
        response = json.loads(line)
        actual = set(response['members'])
        result.update(status=response['status'],expected=len(oracle),actual=len(actual),
                      missing=sorted(oracle-actual),extra=sorted(actual-oracle),diagnostics=response['diagnostics'])
        if 'browse' in response:
            result.update(browse=len(response['browse']), omitted=sorted(oracle-set(response['browse'])))
        if result['lane'] == 'hl7':
            result.update(flagged_extra=len((actual - oracle) & flagged_codes),
                          flagged_kept=len(actual & oracle & flagged_codes))
        result['match'] = response['status']=='complete' and actual==oracle
    (out / 'membership.jsonl').write_bytes(b''.join(corpus.encode(r) for r in results))
    print(Counter((r['lane'],r['shape'],r['status'],r['match']) for r in results))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    compare(corpus.HOME,args.output)
