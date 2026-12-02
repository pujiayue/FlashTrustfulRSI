from types import SimpleNamespace as NS
import unittest

from trustrsi.integrations.flashrsi.runtime.python_failure import removed_module_function
from trustrsi.integrations.flashrsi.runtime.environments import PreparedEnvironments
from trustrsi.integrations.flashrsi.runtime.validation import CandidateExecutionFailure


class PythonFailureTests(unittest.TestCase):
    error="Traceback (most recent call last):\n  File '/tmp/harness/runtime/agent.py', line 10\n" \
          "AttributeError: module 'runtime.web_config' has no attribute 'configure'\n"
    before={'runtime/web_config.py':b'def configure(settings):\n    return settings\n'}
    after={'runtime/web_config.py':b'def settings():\n    return {}\n'}

    def test_removed_original_function_has_file_and_content_witnesses(self):
        found=removed_module_function(self.error,self.before,self.after)
        self.assertEqual(found['file'],'runtime/web_config.py')
        self.assertEqual(found['symbol'],'configure')
        self.assertNotEqual(found['previous_sha256'],found['candidate_sha256'])

    def test_infrastructure_unchanged_and_ambiguous_errors_do_not_become_task_zeros(self):
        for error in (self.error.replace('runtime.web_config','dependency'),self.error*2,
                      self.error.replace('AttributeError','RuntimeError'),
                      "AttributeError: module 'runtime.web_config' has no attribute 'configure'"):
            with self.subTest(error=error):
                self.assertIsNone(removed_module_function(error,self.before,self.after))
        self.assertIsNone(removed_module_function(self.error,self.before,self.before))

    def test_existing_bindings_invalid_python_and_absent_original_function_are_not_certified(self):
        for code in (b'def configure(x):\n return x\n',b'configure = None\n',
                     b'from another import configure\n',b'import another as configure\n',b'def incomplete('):
            with self.subTest(code=code):
                self.assertIsNone(removed_module_function(self.error,self.before,{'runtime/web_config.py':code}))
        self.assertIsNone(removed_module_function(self.error,self.after,self.after|{'other':b'x'}))


class EnvironmentFailureBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_typed_failure_remains_an_error_for_the_original_grader(self):
        environment=PreparedEnvironments.__new__(PreparedEnvironments)
        row=NS(status='error',metrics={},output='',error_message='removed function')
        class Broken:
            async def run(self,*args,**kwargs):raise CandidateExecutionFailure(row)
        environment.bindings={'native-task':Broken()}
        result=await environment.run(None,NS(env='native-task'))
        self.assertIs(result,row)
        self.assertEqual(result.status,'error')
        self.assertEqual(result.metrics,{})

    async def test_ordinary_infrastructure_errors_are_not_converted(self):
        environment=PreparedEnvironments.__new__(PreparedEnvironments)
        class Infrastructure:
            async def run(self,*args,**kwargs):raise RuntimeError('API or environment unavailable')
        environment.bindings={'native-task':Infrastructure()}
        with self.assertRaisesRegex(RuntimeError,'unavailable'):
            await environment.run(None,NS(env='native-task'))
