"""Zero-call preflight must reject a job ID that the live runner would reject."""
import contextlib
import io
import unittest
from unittest.mock import AsyncMock, patch

from trustrsi.experiments.commands import main


class PlanJobIdentityTests(unittest.TestCase):
    def test_invalid_ids_never_reach_configuration_or_model_setup(self):
        for ident in ('dev-dsflash-compose-evo_harness-miniagent-v1011',
                      'dev-dsflash-compose-'+'a'*33,'../outside','ordinary-job'):
            with self.subTest(ident=ident),patch('trustrsi.experiments.commands.execute',new_callable=AsyncMock) as execute:
                with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as error:
                    main(['plan','--config','not-read.json','--job-id',ident])
                self.assertEqual(error.exception.code,2)
                execute.assert_not_called()

    def test_pure_plans_and_valid_hyphenated_ids_keep_working(self):
        for suffix in ([],['--job-id','dev-dsflash-compose-evo-harness-mini-v1019']):
            with patch('trustrsi.experiments.commands.execute',new_callable=AsyncMock) as execute:
                main(['plan','--config','recipe.json',*suffix])
                execute.assert_awaited_once()
