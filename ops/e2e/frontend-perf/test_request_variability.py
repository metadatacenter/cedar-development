import io
import json
import unittest
import zipfile
from collections import Counter
from unittest.mock import patch

import request_variability as analysis
from test_full_stack_review import history


def request(host, ms):
    return dict(url=f'https://{host}.example.org/path', complete=True, durationMs=ms)


class VariabilityTest(unittest.TestCase):
    def test_longest_request_excludes_assets_and_canceled_auth_checks(self):
        counts = Counter()
        metrics = dict(readyMs=100, resources=[
            request('auth', 20), request('resource', 10), request('user', 40), request('designer', 80),
            dict(url='https://auth.example.org/session', complete=False, status=204, canceled=True)])
        self.assertEqual(analysis.page(metrics, counts), dict(ready=100, auth=20, api=40))
        self.assertEqual(counts, dict(auth=1, api=2, authCanceled204=1))
        metrics['resources'][-1]['status'] = 200
        with self.assertRaisesRegex(ValueError, 'Incomplete auth'):
            analysis.page(metrics, counts)

    def test_only_eligible_days_are_fetched_and_original_digests_are_required(self):
        data = history(15)
        archives = {}
        for day, entry in data['reports'].items():
            report = entry['report']
            for sample in report['samples']:
                sample['metrics']['resources'] = [request('auth', int(day) + sample['repeat'])]
            entry.update(artifactId=int(day), canonicalSourceDigest=analysis.digest(report),
                         report=analysis.compact(report))
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, 'w') as archive:
                archive.writestr('report.json', json.dumps(report))
            archives[int(day)] = buf.getvalue()
        cohort = analysis.review(data)['groups'][0]['id'][:12]
        with patch.object(analysis, 'gh', side_effect=lambda path, raw: archives[int(path.split('/')[-2])]) as get:
            result = analysis.summarize(data, cohort)
            self.assertEqual(get.call_count, 14)
            self.assertEqual(result['requests'], {'auth': 14 * 340})
            row = next(r for r in result['rows'] if r['metric'] == 'auth')
            self.assertEqual(row['dailyMs'], list(range(5, 19)))
            self.assertEqual(row['madMs'], 3.5)
            self.assertAlmostEqual(result['medianRelativeMadPercent']['normal/auth'], 350 / 11.5)
            data['reports']['2']['canonicalSourceDigest'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'Changed source'):
                analysis.summarize(data, cohort)

    def test_short_window_rejected_before_download(self):
        data = history(13)
        with patch.object(analysis, 'gh') as get, self.assertRaisesRegex(ValueError, '14 usable dates'):
            analysis.summarize(data, analysis.review(data)['groups'][0]['id'])
        get.assert_not_called()
