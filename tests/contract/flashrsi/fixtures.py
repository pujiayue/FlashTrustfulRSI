import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from flashtrustfulrsi.integrations.flashrsi import FlashRSIAdapter


@unittest.skipUnless(importlib.util.find_spec('flashrsi'), 'native FlashRSI is optional')
class NativeContract(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.adapter = FlashRSIAdapter()

    def miniagent(self):
        harnesses = self.adapter.harnesses
        seed = harnesses.create_seed('miniagent', self.root / 'seed')
        return harnesses.create('miniagent', {
            'name': 'miniagent', 'source_dir': str(seed),
            'llm': {'model_name': 'deepseek-flash', 'api_key': 'offline-fixture',
                    'base_url': 'http://model-gateway/v1', 'max_tokens': 128},
        })

    def benchmark_config(self, name, split='test'):
        samples = {
            'hotpotqa': {'_id': f'hotpot-{split}', 'question': 'Where is the fixture?', 'answer': 'Paris',
                        'context': [['Reference', ['The fixture is in Paris.']]]},
            'musique': {'id': 'musique', 'question': 'Which city?', 'answer': 'Paris', 'answerable': True,
                        'answer_aliases': [],
                        'paragraphs': [{'title': 'Reference', 'paragraph_text': 'Paris'}]},
            'aime': {'id': 1, 'problem': 'What is 40 + 2?', 'answer': 42},
        }
        path = self.root / f'{name}-{split}.jsonl'
        path.write_text(json.dumps(samples[name]) + '\n')
        return {'name': name, 'data_path': {split: str(path)}, **({'year': 2025} if name == 'aime' else {})}
