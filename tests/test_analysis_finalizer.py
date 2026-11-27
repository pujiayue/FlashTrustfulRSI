import unittest
from trustrsi.evidence.final_answer import AnalysisFinalAnswer, EditorFinalAnswer


class FinalizerScopeTests(unittest.TestCase):
    def test_early_readonly_modular_analysis_and_editor_finalization_have_distinct_inputs(self):
        old={'editing':False,'edit_inputs':None,'prompt':'[ModularRSI: analyze]\nModule: agent_loop','config':{'max_turns':22}}
        self.assertTrue(AnalysisFinalAnswer.supports(old, {'turns':1}))
        self.assertFalse(EditorFinalAnswer.supports(old, {'turns':1}))
        for change in ({'editing':True},{'edit_inputs':{'runtime.py':{}}},{'prompt':'[ModularRSI: edit]'}):
            self.assertFalse(AnalysisFinalAnswer.supports({**old,**change}, {'turns':1}))
        self.assertFalse(AnalysisFinalAnswer.supports(old, {'turns':23}))

    def test_quoted_evidence_roundtrips_without_converting_an_actual_tool_call(self):
        import json
        from trustrsi.integrations.flashrsi.workers import encode_quoted_tool_evidence
        value=[{'target':'file','task_ids':['1'],'rationale':'observed <｜｜DSML｜｜ calls>','change':'quote literal'}]
        prompt='[ModularRSI: analyze]\nModule: one'
        def response(text):
            return {'choices':[{'finish_reason':'stop','message':{'content':text}}]}
        original=response(json.dumps(value,ensure_ascii=False))
        result=encode_quoted_tool_evidence(original,prompt)
        self.assertEqual(json.loads(result['choices'][0]['message']['content']),value)
        self.assertNotIn('<｜｜DSML｜｜',result['choices'][0]['message']['content'])
        invalid=response('<｜｜DSML｜｜ calls>do something')
        self.assertIs(encode_quoted_tool_evidence(invalid,prompt),invalid)
        self.assertIs(encode_quoted_tool_evidence(original,'[ModularRSI: edit]'),original)
