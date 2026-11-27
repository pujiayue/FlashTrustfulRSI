"""Read-only search of the published OfficeQA-Pro corpus with FlashRSI's own scorer."""

from dataclasses import replace
import hashlib
import re
from pathlib import Path, PurePosixPath
import tarfile

from trustrsi.core.plugins import PluginSpec
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools


# RUC-NLPIR/FlashRSI prepared release 8e226b748e648d4e001cf247f255cfb9eb752292
CORPUS_SHA256 = '6325a931a8f5c0496c1f519e6c8c41076281b82028f52d66b9c1a877ec261c20'


class CorpusTools(ToolOverlay):
    system_prompt = ('Search the public Treasury Bulletin text corpus with corpus_search. '
                     'Use a filename prefix such as treasury_bulletin_1950 when the question gives a date. '
                     'Use corpus_read with a returned filename and character offset to inspect the table. '
                     'For repeated occurrences within one bulletin, set filename and offset. Plan at most 12 focused lookups, '
                     'then give your best supported answer in <FINAL_ANSWER> tags.')
    schemas = {
        'corpus_search': {'name': 'corpus_search', 'description': 'Find a literal phrase (case-insensitive). '
                         'Returns matching files, character offsets and snippets. An empty query lists files.',
                         'parameters': {'type': 'object', 'properties': {
                             'query': {'type': 'string'}, 'filename_prefix': {'type': 'string'},
                             'start_file': {'type': 'integer'}, 'filename': {'type': 'string'},
                             'offset': {'type': 'integer'}}, 'required': ['query']}},
        'corpus_read': {'name': 'corpus_read', 'description': 'Read up to 6,000 characters from a known file.',
                       'parameters': {'type': 'object', 'properties': {
                           'filename': {'type': 'string'}, 'offset': {'type': 'integer'}},
                           'required': ['filename', 'offset']}}}

    claude_mcp = True
    claude_prompt = system_prompt + " Use the corpus MCP tools directly."
    claude_schemas = schemas

    def __init__(self, docs, task_id):
        self.docs = docs
        self.identity = {'task_id': task_id, 'corpus_sha256': CORPUS_SHA256}
        self.records = []

    def call(self, body):
        name, args = body['name'], body['arguments']
        if len(self.records) >= 48:
            return {'error': 'Corpus tool budget exhausted'}
        if name == 'corpus_read':
            doc = self.docs.get(args['filename']) if isinstance(args.get('filename'), str) else None
            offset = args.get('offset')
            if doc is None or type(offset) is not int or not 0 <= offset <= len(doc):
                result = {'error': 'Unknown document or invalid offset'}
            else:
                result = {'text': doc[offset:offset + 6000], 'length': len(doc)}
        elif name == 'corpus_search':
            query, prefix, start = args.get('query'), args.get('filename_prefix', ''), args.get('start_file', 0)
            if not isinstance(query, str) or len(query) > 256 or not isinstance(prefix, str) or type(start) is not int or start < 0:
                result = {'error': 'Invalid search parameters'}
            elif 'filename' in args:
                doc = self.docs.get(args['filename']) if isinstance(args['filename'], str) else None
                offset = args.get('offset', 0)
                if doc is None or not query or type(offset) is not int or not 0 <= offset <= len(doc):
                    result = {'error': 'Supply a known document, nonempty query and valid offset'}
                else:
                    hits = []
                    for found in re.compile(re.escape(query), re.IGNORECASE).finditer(doc, offset):
                        hits.append(self.hit(args['filename'], doc, found.start()))
                        if len(hits) == 8:
                            break
                    result = {'matches': hits, 'next_offset': hits[-1]['offset'] + len(query) if len(hits) == 8 else None}
            else:
                hits = []
                # IGNORECASE preserves offsets in the original Unicode document.
                match = re.compile(re.escape(query), re.IGNORECASE).search
                names = [n for n in self.docs if n.startswith(prefix)]
                next_file = None
                for index in range(start, len(names)):
                    filename = names[index]
                    text = self.docs[filename]
                    found = match(text)
                    if found:
                        offset = found.start()
                        hits.append(self.hit(filename, text, offset))
                    if len(hits) == 8:
                        next_file = index + 1 if index + 1 < len(names) else None
                        break
                result = {'matches': hits, 'next_file': next_file}
        else:
            result = {'error': 'Unknown corpus operation'}
        self.records.append({'tool': name, 'arguments': args, 'result': result})
        return result

    @staticmethod
    def hit(filename, text, offset):
        return {'filename': filename, 'offset': offset, 'snippet': text[max(0,offset-90):offset+190]}


class OfficeQACorpusEnvironment:
    task_environments = ('officeqa_pro',)

    def __init__(self, services):
        self.archive = Path(services.config['corpus_archive'])

    def prepare(self, tasks):
        docs = {}
        with self.archive.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != CORPUS_SHA256:
                raise ValueError('Published OfficeQA-Pro corpus checksum mismatch')
            stream.seek(0)
            with tarfile.open(fileobj=stream, mode='r|gz') as archive:
                for row in archive:
                    name = PurePosixPath(row.name)
                    if not row.isfile() or name.parent != PurePosixPath('corpus') or name.suffix != '.txt' or name.name in docs:
                        raise ValueError('Unexpected OfficeQA-Pro corpus entry')
                    docs[name.name] = archive.extractfile(row).read().decode('utf-8')
        if len(docs) != 697:
            raise ValueError('Incomplete OfficeQA-Pro public corpus')
        self.docs = dict(sorted(docs.items()))
        self.tasks = {task.task_id: task for task in tasks}
        return {'public_documents': len(docs), 'corpus_sha256': CORPUS_SHA256, 'model_calls': 0}

    async def run(self, agent, task):
        if self.tasks.get(task.task_id) != task:
            raise ValueError('Unprepared OfficeQA-Pro task')
        tools = CorpusTools(self.docs, task.task_id)
        row = await run_with_tools(agent, task.question, tools)
        event = {'type': 'OfficeQACorpus', **tools.identity, 'operations': tools.records}
        return replace(row, messages=(*row.messages, event))


SPEC = PluginSpec('officeqa-public-corpus', 'environment', OfficeQACorpusEnvironment,
                  dimensions=('T1',), stages=('S4',), requires=('frozen_task_assets', 'utility_oracle'),
                  scope='Published public corpus search and native OfficeQA-Pro answer grading')
