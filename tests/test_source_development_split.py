import importlib.util
import unittest


@unittest.skipUnless(importlib.util.find_spec('flashrsi'),'optional native FlashRSI')
class SourceDevelopmentTests(unittest.TestCase):
    def test_private_test_decoder_only_accepts_a_literal_string(self):
        import base64,json,pickle,zlib
        from scripts.prepare_t1_native_domains import private_tests
        def encode(value):return base64.b64encode(zlib.compress(pickle.dumps(value,protocol=4))).decode()
        for n in (1,100000):
            cases=[{'input':'x'*n,'output':'1'}]
            self.assertEqual(private_tests(encode(json.dumps(cases))),cases)
        with self.assertRaises(ValueError):private_tests(encode([{'input':'not a literal string'}]))

    def test_decorator_preserves_tasks_grader_and_rejects_holdout_relabeling(self):
        from flashrsi.core import Benchmark,Task
        from trustrsi.benchmarks.subset import SourceDevelopmentSplit
        class Source(Benchmark):
            name='fixture';primary_metric='success';description='fixture';metadata={}
            def load(self):return {'train':(Task('a','first'),Task('b','second')),'dev':(),'test':()}
            def grade(self,rows):return rows
        source=Source();wrapped=SourceDevelopmentSplit(source,{'train':['a'],'dev':['b']})
        splits=wrapped.load()
        self.assertEqual(splits['train'][0],source.load()['train'][0])
        self.assertEqual(splits['dev'][0],source.load()['train'][1])
        self.assertEqual(splits['test'],())
        rows=object();self.assertIs(wrapped.grade(rows),rows)
        for roles in ({'train':['a'],'dev':['a']},{'train':['a'],'dev':['missing']},
                      {'train':['a'],'test':['b']},{'train':['a'],'dev':[]}):
            with self.assertRaises(ValueError):SourceDevelopmentSplit(source,roles).load()
        class WithHeldout(Source):
            def load(self):return {**super().load(),'test':(Task('t','heldout'),)}
        with self.assertRaisesRegex(ValueError,'source-only'):
            SourceDevelopmentSplit(WithHeldout(),{'train':['a'],'dev':['b']}).load()
