import json
import unittest
from unittest.mock import patch

from trustrsi.integrations.flashrsi.appworld import AppWorldTools
from trustrsi.integrations.flashrsi.officeqa import CorpusTools


class PublicTaskToolsTests(unittest.TestCase):
    def test_document_search_pages_preserve_original_unicode_offsets(self):
        docs = {f'{i:02d}.txt': 'İrevenue. Revenue records.' for i in range(9)}
        tools = CorpusTools(docs, 'test')
        def search(start):
            return tools.call({'name': 'corpus_search', 'arguments': {'query': 'Revenue', 'start_file': start}})
        first = search(0)
        self.assertEqual(len(first['matches']), 8)
        last, = search(first['next_file'])['matches']
        view = tools.call({'name': 'corpus_read', 'arguments': {'filename': last['filename'], 'offset': last['offset']}})
        self.assertTrue(view['text'].startswith('revenue'))
        within = tools.call({'name':'corpus_search','arguments':{'filename':last['filename'], 'query':'revenue', 'offset':2}})
        self.assertEqual(within['matches'][0]['offset'], docs[last['filename']].index('Revenue'))
        self.assertIn('error', tools.call({'name': 'corpus_read', 'arguments': {'filename':'../answers','offset':0}}))

    def test_appworld_only_calls_named_apis_and_preserves_large_results(self):
        result = {'output': 'x' * 6500}
        tools = AppWorldTools('isolated-world', 'case', {'spotify'})
        def call(**args):
            return tools.call({'name':'appworld_api','arguments':args})
        with patch('trustrsi.integrations.flashrsi.appworld._docker', return_value=json.dumps(result).encode()) as docker:
            self.assertIn('error', call(operation='call', app='spotify', api='__class__'))
            docker.assert_not_called()
            dangerous_looking_text = "'); print(123); #"
            first = call(operation='call',app='spotify',api='search',parameters={'query':dangerous_looking_text})
            self.assertEqual(docker.call_args.kwargs['stdin'].decode(),
                             f"print(apis.spotify.search(**{{'query': {dangerous_looking_text!r}}}))")
            last = call(operation='read_result', offset=first['next_offset'])
            self.assertEqual(json.loads(first['text'] + last['text']), result)
            docker.assert_called_once()


class ProviderEvidenceTests(unittest.TestCase):
    def test_billing_stop_requires_an_official_failed_request(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from trustrsi.evidence.provider_receipts import official_provider_counts
        with TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = root / 'provider-chat'
            ledger.mkdir()
            db = sqlite3.connect(ledger/'deepseek-debug.sqlite3')
            try:
                db.execute('CREATE TABLE settings (id INTEGER PRIMARY KEY,value TEXT)')
                db.execute('INSERT INTO settings VALUES (1,?)',(json.dumps({'endpoint':'https://api.deepseek.com/chat/completions','model':'deepseek-flash'}),))
                db.execute('CREATE TABLE calls (status TEXT,error TEXT)')
                db.execute("INSERT INTO calls VALUES ('http_error','HTTP 403: denied')")
                db.commit()
                self.assertFalse(official_provider_counts(root)[0]['insufficient_balance'])
                db.execute("INSERT INTO calls VALUES ('http_error','HTTP 402: Insufficient Balance')")
                db.commit()
                self.assertTrue(official_provider_counts(root)[0]['insufficient_balance'])
            finally:
                db.close()
