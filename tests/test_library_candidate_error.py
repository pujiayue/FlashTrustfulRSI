"""Library tasks retain authenticated candidate errors without masking other failures."""
from contextlib import nullcontext
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from trustrsi.integrations.flashrsi.runtime.library_patch import LibraryPatchEnvironment
from trustrsi.integrations.flashrsi.runtime.validation import CandidateExecutionFailure


class Environment(LibraryPatchEnvironment):
    def collect(self, *args):
        raise AssertionError('An error trajectory must not be submitted')

    def grade(self, *args):
        raise AssertionError('A verifier must not claim to score an unsubmitted patch')


class LibraryCandidateErrorTests(unittest.IsolatedAsyncioTestCase):
    async def run_environment(self, outcome):
        task = NS(task_id='fixed', question='developer task')
        env = Environment.__new__(Environment)
        env.tasks = {'fixed':(task,{},'immutable-image')}
        with patch('trustrsi.integrations.flashrsi.runtime.library_patch.checkout',return_value=nullcontext('container')), \
             patch('trustrsi.integrations.flashrsi.runtime.library_patch.SourceFiles'), \
             patch('trustrsi.integrations.flashrsi.runtime.library_patch.run_with_tools',new=outcome):
            return await env.run(NS(),task)

    async def test_authenticated_candidate_error_is_returned_as_error(self):
        row = NS(status='error',output='',error_message='invalid syntax')
        result = await self.run_environment(AsyncMock(side_effect=CandidateExecutionFailure(row)))
        self.assertIs(result,row)
        self.assertEqual(result.status,'error')

    async def test_unwitnessed_error_remains_incomplete(self):
        with self.assertRaisesRegex(ValueError,'did not finish'):
            await self.run_environment(AsyncMock(return_value=NS(status='error')))

    async def test_provider_or_infrastructure_failure_is_not_a_candidate_score(self):
        with self.assertRaisesRegex(RuntimeError,'BudgetExceeded'):
            await self.run_environment(AsyncMock(side_effect=RuntimeError('BudgetExceeded')))
