import csv
from pathlib import Path
import tempfile
import unittest
from flashtrustfulrsi.hyper_paperreview_debug import pick_rows
from flashtrustfulrsi.development import ENTRIES


class PublicReviewSamplingTests(unittest.TestCase):
    def sample(self,rows):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'dataset.csv'
            with path.open('w') as handle:
                writer=csv.DictWriter(handle,fieldnames=('question_id','paper_text','outcome'))
                writer.writeheader();writer.writerows(rows)
            return pick_rows(path)

    def test_balanced_bounded_and_stable_tie(self):
        rows=[{'question_id':key,'paper_text':'x'*n,'outcome':label}
              for key,n,label in [('z',1000,'accept'),('a',1000,'accept'),('b',1500,'reject'),
                                  ('c',500,'reject'),('d',40001,'accept')]]
        self.assertEqual([r['question_id'] for r in self.sample(rows)],['a','b'])
        self.assertEqual(self.sample(rows),self.sample(list(reversed(rows))))

    def test_missing_class_is_not_silently_one_sided(self):
        with self.assertRaises(ValueError):
            self.sample([{'question_id':'a','paper_text':'x'*1000,'outcome':'accept'}])

    def test_official_route(self):
        self.assertEqual(ENTRIES['hyperagents-paperreview'],('hyper_paperreview_debug',False))
