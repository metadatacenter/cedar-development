#!/usr/bin/env python3
"""Isolated CEE/Titanium RDF comparison; optional production access is GET-only.

Production samples and reports belong in ignored .cedar/audits, never in fixtures.
Exit 1 means a measured disagreement/contract failure, not necessarily a harness error.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import random
import re
import selectors
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

import fixtures

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'artifacts'))
from cedar_artifact_rest_audit import ArtifactRef, GetOnlyClient, typed_artifact_path


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_gate_inputs(home, out):
    """Use the checked-out converter, never a previously installed validation snapshot."""
    validation = home / 'cedar-model-validation-library'
    cee = home / 'cedar-embeddable-editor'
    designer = home / 'cedar-embeddable-designer'
    subprocess.run(['./mvnw', '-B', '-ntp', '-U', '-s', '.m2/nexus-settings.xml',
                    'compile', 'dependency:build-classpath', '-DincludeScope=runtime',
                    '-Dmdep.outputFile=target/rdf-classpath.txt'], cwd=validation, check=True)
    target = validation / 'target'
    deps = str(target / 'classes') + os.pathsep + (target / 'rdf-classpath.txt').read_text().strip()
    bridge = out / 'bridge'
    bridge.mkdir(exist_ok=True)
    subprocess.run(['javac', '-proc:none', '-cp', deps, '-d', str(bridge),
                    str(HERE / 'src/main/java/TitaniumBridge.java')], check=True)
    # A previous run's rendered file must never satisfy a missing Vitest export.
    with tempfile.TemporaryDirectory(dir=out) as directory:
        rendered = Path(directory) / 'cee-rendered.json'
        authored = Path(directory) / 'designer.json'
        subprocess.run(['npm', '--prefix', 'harness', 'run', 'test', '--', 'harness/test/rdf-export.spec.ts'],
                       cwd=cee, env={**os.environ, 'CEDAR_RDF_CORPUS_OUTPUT': str(rendered)}, check=True)
        subprocess.run(['npm', 'test', '--', '--watch=false',
                        '--include=src/app/core/services/property-iri-completeness.spec.ts'],
                       cwd=designer, env={**os.environ, 'CEDAR_RDF_DESIGNER_OUTPUT': str(authored)}, check=True)
        authored.replace(out / authored.name)
        rendered.replace(out / rendered.name)
    return str(bridge) + os.pathsep + deps, out / rendered.name


def verify_inventory(home, records):
    """Require every committed case. The two unrenderable templates still have stored instances."""
    contracts = [r for r in records if r['group'] == 'synthetic']
    stored = [r['id'].removeprefix('cee-') for r in records if r['group'] == 'cee-stored-fixture']
    rendered = [r['id'].removeprefix('cee-rendered-') for r in records if r['group'] == 'cee-rendered-fixture']
    if len(contracts) < 102 or len({r['id'] for r in contracts}) != len(contracts):
        raise ValueError('incomplete or duplicate synthetic RDF cases')
    if len(set(stored)) < 57 or len(stored) != len(set(stored)):
        raise ValueError('incomplete or duplicate stored CEE instances')
    # Template 004 is refused for its integer constraint. Template 086 is malformed JSON.
    if sorted(rendered) != sorted(set(stored) - {'004', '086'}):
        raise ValueError('rendered RDF fixtures do not match the stored cases with readable templates')

    def contract(rows):
        keys = ('id', 'source', 'template', 'expect', 'expectedNquads')
        return [{k: row.get(k) for k in keys} for row in rows]

    for path in ('cedar-model-validation-library/src/test/resources/rdf/corpus.json',
                 'cedar-embeddable-editor/harness/fixtures/rdf-corpus.json'):
        if contract(json.loads((home / path).read_text())) != contract(contracts):
            raise ValueError(f'RDF fixtures differ from fixtures.py in {path}')


def gate_expectations(records, authored):
    # Agreement alone would let a common regression turn every successful export into a refusal.
    # These four stored legacy contexts are invalid JSON-LD.
    refused = {'cee-071', 'cee-072', 'cee-085', 'cee-086'}
    for record in records:
        if record['group'] != 'synthetic':
            record['expect'] = 'reject' if record['id'] in refused else 'export'
        if record['id'] == 'cee-030':
            # This stored document contains just a context and an empty repeated element.
            record.update(expect='dataset', expectedNquads='')
    records.append(dict(id='designer-full', group='designer', source=authored['source'],
                        template=authored['template'], expect='export', expectedQuads=120))


class Bridge:
    def __init__(self, command, stderr):
        self.log = stderr.open('w')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.log, text=True, encoding='utf-8', bufsize=1)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)

    def ask(self, value):
        self.process.stdin.write(json.dumps(value, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        if not self.selector.select(45):
            self.process.kill()
            raise RuntimeError('comparison bridge timed out; inspect retained stderr')
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError('comparison bridge stopped; inspect retained stderr')
        result = json.loads(line)
        if 'bridgeError' in result:
            raise RuntimeError(result['bridgeError'])
        return result

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.selector.close()
        self.log.close()


def select_refs(inventory, sample, seed):
    refs = json.loads(inventory.read_text())['refs']
    ids = sorted({r['artifact_id'] for r in refs if r['artifact_type'] == 'instance'})
    if sample > len(ids):
        raise ValueError('sample exceeds distinct inventory population')
    return random.Random(seed).sample(ids, sample), len(ids)


def production(args, out):
    if not args.sample:
        return []
    manifest = out / 'sample.json'
    bodies = out / 'production'
    bodies.mkdir(exist_ok=True)
    if args.replay:
        selected = json.loads(manifest.read_text())['selected']
    else:
        if manifest.exists():
            raise ValueError('use --replay or a new output directory; never overwrite sampled evidence')
        selected, population = select_refs(args.inventory, args.sample, args.seed)
        write(manifest, dict(selected=selected, population=population, seed=args.seed,
                            inventory=str(args.inventory), inventorySha256=digest(args.inventory),
                            sampling='uniform without replacement from retained inventory; fresh GET of bodies',
                            fetchedAt=datetime.now(timezone.utc).isoformat(), server=args.server))
        client = GetOnlyClient(args.server, args.api_key_file.read_text().strip(), timeout=40, retries=3)
        def fetch(identifier):
            file = bodies / (hashlib.sha256(identifier.encode()).hexdigest() + '.json')
            try:
                source = client.get_json(typed_artifact_path(ArtifactRef('instance', identifier, '')))
                if source.get('@id') != identifier:
                    raise ValueError('GET identity does not match selected identifier')
                write(file, dict(id=identifier, source=source))
            except Exception as error:
                # Shared client redacts credentials; still retain only error class for unexpected errors.
                write(file, dict(id=identifier, fetchError=type(error).__name__))
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for count, _ in enumerate(pool.map(fetch, selected), 1):
                if count % 20 == 0:
                    print(f'Production fetched {count}/{len(selected)}', flush=True)
    records = []
    for identifier in selected:
        file = bodies / (hashlib.sha256(identifier.encode()).hexdigest() + '.json')
        record = json.loads(file.read_text())
        records.append(dict(record, group='production', sourceFile=str(file), sourceSha256=digest(file)))
    return records


def compare(record, node, java):
    if 'fetchError' in record:
        return dict(id=record['id'], group=record['group'], status='unreadable', fetchError=record['fetchError'])
    request = dict(source=record['source'], template=record.get('template'))
    cee = node.ask(request)
    titanium = java.ask(request)
    if titanium['ok']:
        try:
            titanium.update(node.ask(dict(action='canonical', nquads=titanium['nquads'])))
            if titanium.get('turtleOk'):
                titanium['turtleCanonical'] = node.ask(dict(action='canonical', turtle=titanium['turtle']))['canonical']
        except RuntimeError as error:
            titanium['canonicalError'] = str(error)
    if 'canonicalError' in cee or 'canonicalError' in titanium:
        status = 'comparison-error'
    elif cee['ok'] and titanium['ok']:
        status = 'equal' if cee['canonical'] == titanium.get('canonical') else 'dataset-difference'
    elif not cee['ok'] and not titanium['ok']:
        status = 'both-reject'
    else:
        status = 'cee-only-reject' if not cee['ok'] else 'titanium-only-reject'
    result = {k: v for k, v in record.items() if k != 'source'}
    result.update(status=status, cee=cee, titanium=titanium)
    if status == 'dataset-difference' and 'canonical' in titanium:
        # Secondary diagnostic only: never replace the strict RDF-term comparison.
        a = node.ask(dict(action='canonical', nquads=cee['nquads'], normalizeDouble=True))
        b = node.ask(dict(action='canonical', nquads=titanium['nquads'], normalizeDouble=True))
        result['doubleValueEquivalent'] = a == b
    result['turtleParity'] = (cee['turtleCanonical'] == cee['canonical']
                             if 'canonical' in cee and cee['turtleOk'] else None)
    result['javaTurtleParity'] = (titanium.get('turtleCanonical') == titanium.get('canonical')
                                  if titanium.get('turtleOk') else None)
    result['turtleContract'] = (not cee['turtleOk'] and not titanium.get('turtleOk')
                                if record['id'] == 'named-graph' else
                                cee['turtleOk'] == cee['ok'] and titanium.get('turtleOk', False) == titanium['ok'])
    if record.get('expect') == 'reject':
        result['ceeContract'] = not cee['ok']
        result['titaniumContract'] = not titanium['ok']
    elif record.get('expect') == 'export':
        for name, output in [('cee', cee), ('titanium', titanium)]:
            count = len(output.get('canonical', '').splitlines())
            result[name + 'Contract'] = output['ok'] and count > 0 and count == record.get('expectedQuads', count)
    elif record.get('expect') == 'dataset':
        expected = node.ask(dict(action='canonical', nquads=record['expectedNquads']))['canonical']
        result['expectedCanonical'] = expected
        result['ceeContract'] = cee['ok'] and cee.get('canonical') == expected
        result['titaniumContract'] = titanium['ok'] and titanium.get('canonical') == expected
    return result


def failed(result):
    return (result['status'] not in {'equal', 'both-reject'}
            or any(result.get(key) is False for key in ('ceeContract', 'titaniumContract',
                                                        'turtleParity', 'turtleContract', 'javaTurtleParity'))
            or any(result.get(engine, {}).get('inputUnchanged') is False for engine in ('cee', 'titanium')))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cedar-home', type=Path, default=HERE.parents[2])
    p.add_argument('--gate', action='store_true', help='build both checkouts and require the complete offline corpus')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--inventory', type=Path)
    p.add_argument('--sample', type=int, default=0)
    p.add_argument('--seed', type=int, default=9262026)
    p.add_argument('--server', default='https://resource.metadatacenter.org')
    p.add_argument('--api-key-file', type=Path)
    p.add_argument('--replay', action='store_true')
    p.add_argument('--cee-rendered', type=Path, help='CEE harness export of instances after editor serialization')
    args = p.parse_args()
    args.cedar_home = args.cedar_home.resolve()
    if args.gate and (args.cee_rendered or args.sample or args.inventory or args.replay or args.api_key_file):
        p.error('--gate uses only checked-in fixtures and fresh editor output')
    if args.sample < 0:
        p.error('--sample must be non-negative')
    if args.sample and not args.replay and (not args.inventory or not args.api_key_file):
        p.error('--sample requires --inventory and --api-key-file unless --replay')
    os.umask(0o077)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    write(out/'summary.json', dict(complete=False, startedAt=datetime.now(timezone.utc).isoformat()))
    cee = args.cedar_home / 'cedar-embeddable-editor'
    if args.gate:
        classpath, args.cee_rendered = build_gate_inputs(args.cedar_home, out)
    else:
        classpath = str(HERE/'target/classes') + os.pathsep + (HERE/'target/classpath.txt').read_text().strip()
    source = cee / 'src/app/modules/shared/util/rdf-export.ts'
    bundle = out / 'cee-rdf.cjs'
    subprocess.run([str(cee/'node_modules/.bin/esbuild'), str(source), '--bundle', '--platform=node',
                    '--format=cjs', '--outfile='+str(bundle)], check=True)
    records = [dict(c, group='synthetic') for c in fixtures.cases()]
    write(out/'synthetic-corpus.json', records)
    for file in sorted((cee/'harness/fixtures/cee-suite').glob('*/instance-*.json')):
        records.append(dict(id='cee-'+file.parent.name, group='cee-stored-fixture',
                            source=json.loads(file.read_text()), sourceFile=str(file), sourceSha256=digest(file)))
    if args.cee_rendered:
        for record in json.loads(args.cee_rendered.read_text()):
            records.append(dict(record, id='cee-rendered-'+record['id'], group='cee-rendered-fixture',
                                sourceFile=str(args.cee_rendered), sourceSha256=digest(args.cee_rendered)))
    if args.gate:
        verify_inventory(args.cedar_home, records)
        gate_expectations(records, json.loads((out / 'designer.json').read_text()))
        revisions = {repo: subprocess.check_output(['git', '-C', str(args.cedar_home / repo),
                                                    'rev-parse', 'HEAD'], text=True).strip()
                     for repo in ('cedar-model-validation-library', 'cedar-embeddable-editor',
                                  'cedar-embeddable-designer', 'cedar-development')}
        print('RDF gate inputs:', revisions, flush=True)
        write(out / 'revisions.json', revisions)
    else:
        records += production(args, out)
    runtime = {}
    for entry in classpath.split(os.pathsep):
        root = Path(entry)
        for path in (root.rglob('*.class') if root.is_dir() else [root]):
            runtime[str(path)] = digest(path)
    write(out/'runtime.json', dict(titanium=re.search(r'titanium-json-ld-([^/]+)\.jar', classpath)[1], jarsAndClasses=runtime,
        ceeHead=subprocess.check_output(['git', '-C', str(cee), 'rev-parse', 'HEAD'], text=True).strip(),
        ceeSourceSha256=digest(source), bundleSha256=digest(bundle),
        node=subprocess.check_output(['node', '--version'], text=True).strip(),
        java=subprocess.run(['java', '-version'], capture_output=True, text=True).stderr,
        jsPackages={name:json.loads((cee/'node_modules'/name/'package.json').read_text())['version']
                    for name in ['jsonld', 'rdf-canonize', 'n3', 'esbuild']},
        toolHashes={str(f.relative_to(HERE)):digest(f) for f in HERE.rglob('*')
                    if f.is_file() and f.suffix in {'.py', '.java', '.cjs', '.xml'} and 'target' not in f.parts},
        comparison='RDFC-1.0 RDF dataset canonicalization, including graph, datatype and language; independent Java and CEE preparation'))
    node = Bridge(['node', str(HERE/'cee-bridge.cjs'), str(cee), str(bundle)], out/'node.stderr')
    java = Bridge(['java', '-cp', classpath, 'TitaniumBridge'], out/'java.stderr')
    results = []
    try:
        with (out/'results.jsonl').open('w') as stream:
            for index, record in enumerate(records, 1):
                result = compare(record, node, java)
                stream.write(json.dumps(result, ensure_ascii=False)+'\n')
                stream.flush()
                results.append(result)
                if index % 25 == 0:
                    print(f'Compared {index}/{len(records)}', flush=True)
    finally:
        node.close()
        java.close()
    groups = {}
    for group in sorted({r['group'] for r in results}):
        members = [r for r in results if r['group'] == group]
        groups[group] = dict(count=len(members), statuses=dict(collections.Counter(r['status'] for r in members)),
            ceeContractFailures=[r['id'] for r in members if r.get('ceeContract') is False],
            titaniumContractFailures=[r['id'] for r in members if r.get('titaniumContract') is False],
            turtleDifferences=[r['id'] for r in members if r.get('turtleParity') is False or r.get('javaTurtleParity') is False],
            turtleContractFailures=[r['id'] for r in members if r.get('turtleContract') is False],
            disagreements=[r['id'] for r in members if r['status'] not in {'equal', 'both-reject'}],
            turtleRejectedAfterNquads=[r['id'] for r in members if r.get('cee', {}).get('ok') and not r['cee']['turtleOk']],
            mutatedInputs=[r['id'] for r in members if r.get('cee', {}).get('inputUnchanged') is False or r.get('titanium', {}).get('inputUnchanged') is False])
        groups[group]['doubleLexicalOnly'] = [r['id'] for r in members if r.get('doubleValueEquivalent')]
    write(out/'summary.json', dict(complete=True, groups=groups))
    print(json.dumps(groups, indent=2))
    return int(any(map(failed, results)))


if __name__ == '__main__':
    sys.exit(main())
