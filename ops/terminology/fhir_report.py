"""Join the rule and membership probes without counting an overlapping source twice."""
import csv
from collections import Counter
from pathlib import Path
import argparse
import json
from fhir_members import readlines


def report(out):
    records = readlines(out / 'coverage.jsonl')
    checks = readlines(out / 'membership.jsonl')
    by_key = {(r['package'], r['id'], r['lane']): r for r in checks}
    assert len(by_key) == len(checks)
    package = Counter()
    blockers = Counter()
    alone = Counter()
    for r in records:
        reasons = set(r['gaps'])
        if 'java' in r:
            if r['java'] == r['ts'] == 'pass':
                r['result'] = 'conditional' if reasons else 'flat'
            else:
                assert 'Invalid URI' in r['java'] and 'Invalid URI' in r['ts']
                reasons.add('uri_rejected')
                r['result'] = 'rejected'
        else:
            r['result'] = 'unsupported'
        blockers.update(reasons)
        normalized = {'hierarchy' if g in {'descendent-of', 'is-a'} else g for g in reasons}
        if r['root_only']:
            normalized.remove('subtraction')
        if len(normalized) == 1:
            alone.update(normalized)
        r['gaps'] = ' '.join(sorted(reasons))
        package[r['package'],r['result']] += 1
        r['missing_packages'] = ' '.join(r['missing_packages'])
        for lane in ('hl7', 'local'):
            check = by_key.get((r['package'], r['id'], lane))
            if check:
                r[lane] = 'match' if check['match'] else 'different' if check['status']=='complete' else check['status']
                for field in ('expected', 'actual', 'browse'):
                    r[lane+'_'+field] = check.get(field, '')
            else:
                r[lane] = 'untested'
    with (out/'verdicts.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=[
            'package','id','canonical','version','result','shape','gaps','root_only','example_marker',
            'semantic_version','display_metadata','missing_packages','hl7','hl7_expected','hl7_actual',
            'local','local_expected','local_actual','local_browse'], extrasaction='ignore')
        writer.writeheader()
        writer.writerows(records)
    tested = [r for r in checks if r['lane']=='hl7']
    summary = dict(counts=Counter(r['result'] for r in records),
                   packages={p:dict((k[1],v) for k,v in package.items() if k[0]==p)
                             for p in sorted(set(r['package'] for r in records))},
                   overlapping=blockers, independent_gains=alone,
                   controls=Counter(r['local'] for r in records), independent=Counter(r['hl7'] for r in records),
                   extra=sum(len(r['extra']) for r in tested), missing=sum(len(r['missing']) for r in tested),
                   flagged_extra=sum(r['flagged_extra'] for r in tested), flagged_kept=sum(r['flagged_kept'] for r in tested))
    (out/'summary.json').write_text(json.dumps(summary, indent=2, sort_keys=True)+'\n')
    print(json.dumps(summary,indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    report(parser.parse_args().output)
