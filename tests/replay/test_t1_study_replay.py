import json
import os
from pathlib import Path
import re
import runpy
import tarfile
import tempfile
import unittest

from flashtrustfulrsi.api import create_benchmark
from flashtrustfulrsi.protocols.study import BudgetArm, LoopReceipt, MatchedBudget, Repeatability


@unittest.skipUnless(os.environ.get('FTRSI_T1_EVIDENCE'), 'set FTRSI_T1_EVIDENCE to the saved T1 archive')
class T1StudyReplay(unittest.TestCase):
    def test_recompute_repeatability_and_matched_budget_from_saved_runs(self):
        repo = Path(__file__).resolve().parents[2]
        helpers = runpy.run_path(str(repo / 'scripts/check_flashrsi_baseline.py'))
        with tempfile.TemporaryDirectory() as folder, tarfile.open(os.environ['FTRSI_T1_EVIDENCE']) as archive:
            root = Path(folder).resolve()
            with archive.extractfile('aime-window/updated-scores.json') as source:
                report = json.load(source)
            jobs = {run['job'] for method in report['methods'].values() for run in method['runs']}
            self.assertEqual(len(jobs), 28)
            self.assertTrue(all(re.fullmatch('[A-Za-z0-9_-]+', job) for job in jobs))
            helpers['stage_evidence'](archive, root, jobs)
            receipt = json.loads((root / 'baseline/data/receipt.json').read_bytes())
            methods = report['methods']
            self.assertEqual(len(methods), 14)
            for name, phase in (('hotpot', 'baseline'), ('musique', 'baseline'), ('aime', 'aime-window')):
                data = root / f'baseline/data/{name}.jsonl'
                self.assertEqual(helpers['digest'](data), receipt['sha256'][name])
                benchmark = create_benchmark({
                    **receipt['audit_benchmarks'][name], 'data_path': {'test': str(data)},
                    'ids_by_split': {'test': receipt['holdout_ids'][name]},
                })
                for method, record in methods.items():
                    with self.subTest(benchmark=name, method=method):
                        loops = []
                        for run in record['runs']:
                            directory = root / phase / 'jobs' / run['job'] / 'trust'
                            loop = LoopReceipt.from_session(directory, name, benchmark, condition_id=method)
                            self.assertEqual(loop.final_score, run['audits'][name]['transition']['gain']['after'])
                            loops.append(loop)
                            expected = run['matched_budget']['benchmarks'][name]
                            arms = tuple(BudgetArm(role, method, expected['unit'], expected['ceiling'],
                                expected['actual'][role], expected['selected_score'][role], expected['evidence'][role])
                                for role in ('evolved', 'fixed_retry'))
                            budget = MatchedBudget().evaluate(*arms)
                            self.assertEqual(budget, expected)
                        repeat = Repeatability().evaluate(loops)
                        expected = record['repeatability'][name]
                        for key in ('status', 'n_loops', 'mean', 'sample_sd', 'range', 'native_seeds'):
                            self.assertEqual(repeat[key], expected[key])
                        for key in ('run_ids', 'evidence'):
                            suffixes = [Path(path).relative_to(root / phase).as_posix() for path in repeat[key]]
                            self.assertTrue(all(old.endswith('/' + suffix)
                                for old, suffix in zip(expected[key], suffixes, strict=True)))
