"""Review a hosted full-stack window while the original network traces are available."""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from calibration_review import DAYS, digest, gh, mad, zip_json
from full_stack_review import compact, review, validate

# Separate browser requests to the service vhosts from frontend asset downloads.
SERVICES = {'resource', 'user', 'open', 'monitor', 'terminology', 'bridge', 'worker', 'messaging', 'group'}


def page(metrics, counts):
    """Longest completed request per service class, without summing overlapping requests."""
    values = {'ready': metrics['readyMs']}
    for resource in metrics['resources']:
        host = urlsplit(resource['url']).hostname.split('.')[0]
        kind = 'auth' if host == 'auth' else 'api' if host in SERVICES else None
        if not kind:
            continue
        if kind == 'auth' and resource.get('canceled') and resource.get('status') == 204:
            counts[kind + 'Canceled204'] += 1
            continue
        elapsed = resource.get('durationMs')
        if (not resource['complete'] or type(elapsed) not in (int, float)
                or not math.isfinite(elapsed) or elapsed < 0):
            raise ValueError(f'Incomplete {kind} request')
        counts[kind] += 1
        values[kind] = max(values.get(kind, 0), elapsed)
    return values


def summarize(history, cohort):
    # A GitHub run can have several attempts. Carry each history key through the
    # existing selection so we download exactly the attempt chosen for each day.
    entries = history['reports']
    tagged = {key: dict(e, run=dict(e['run'], historyKey=key)) for key, e in entries.items()}
    groups = [g for g in review(dict(history, reports=tagged))['groups'] if g['id'].startswith(cohort)]
    if len(groups) != 1 or groups[0]['count'] < DAYS:
        raise ValueError('Select one full-stack cohort with at least 14 usable dates')
    group = groups[0]
    counts = Counter()
    series = defaultdict(list)
    for day, run in zip(group['windowDates'], group['runs'], strict=True):
        entry = entries[run['historyKey']]
        artifact = int(entry['artifactId'])
        raw = gh(f'repos/metadatacenter/cedar-development/actions/artifacts/{artifact}/zip', raw=True)
        report = zip_json(raw, 'report.json')
        if digest(report) != entry['canonicalSourceDigest']:
            raise ValueError(f'Changed source report for {day}')
        identity, date, _ = validate(compact(report))
        if digest(identity) != group['id'] or date != day:
            raise ValueError(f'Unexpected measurement for {day}')
        cells = defaultdict(list)
        for sample in report['samples']:
            key = (sample['scenario'], sample['profile'], sample['cache'])
            for metric, value in page(sample['metrics'], counts).items():
                cells[key + (metric,)].append(value)
        for key, values in cells.items():
            if len(values) != 5:
                raise ValueError(f'Inconsistent request coverage for {key} on {day}')
            series[key].append(median(values))
    rows = []
    relative = defaultdict(list)
    for (scenario, profile, cache, metric), values in sorted(series.items()):
        if len(values) != DAYS:
            raise ValueError(f'Incomplete {metric} series for {scenario}/{profile}/{cache}')
        if median(values) > 0:
            relative[profile, metric].append(100 * mad(values) / median(values))
        rows.append(dict(scenario=scenario, profile=profile, cache=cache, metric=metric,
                         minMs=min(values), medianMs=median(values), maxMs=max(values),
                         madMs=mad(values), dailyMs=values))
    return dict(cohort=group['id'], dates=group['windowDates'], runs=group['runs'],
                requests=counts, rows=rows,
                medianRelativeMadPercent={f'{p}/{m}': median(v) for (p, m), v in sorted(relative.items())})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path, help='full-stack-history.json from the readiness review')
    parser.add_argument('cohort', help='Unique full-stack cohort ID or prefix')
    args = parser.parse_args()
    print(json.dumps(summarize(json.loads(args.history.read_text()), args.cohort), indent=2))
