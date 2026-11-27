"""Original WorkBench tools and state-based grading through any bound harness."""
import ast
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.runtime.process import NativeProcess
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools
from trustrsi.provider import write_json


class WorkBenchTools(ToolOverlay):
    def __init__(self, session, identity, max_calls=48, native_catalog=()):
        self.session = session
        self.identity = identity
        self.records = []
        self.error = None
        self.max_calls = max_calls
        self.lock = Lock()
        self.schemas = {'workbench_call': {
            'name': 'workbench_call',
            'description': 'Execute one listed native WorkBench tool.\n' + session.initial['tools'],
            'parameters': {'type': 'object', 'properties': {
                'tool_name': {'type': 'string'},
                'arguments': {'type': 'object', 'additionalProperties': {'type': 'string'}}},
                'required': ['tool_name', 'arguments'], 'additionalProperties': False}}}
        self.system_prompt = (
            "Today's date is Thursday, 2023-11-30 and the current time is 00:00:00. "
            'Use workbench_call with the exact native tool name and string keyword arguments. '
            f'Tools affect a fresh task-local simulated database, with a limit of {max_calls} calls. '
            'Make individual workbench_call requests. Avoid shell loops that issue many tool calls. '
            'A text claim of completion does not perform an action.')
        self.claude_mcp = identity.get('claude_transport') == 'mcp'
        self.claude_schemas = {}
        self.claude_names = {}
        for index, tool in enumerate(native_catalog):
            name = tool['name']
            alias = f"wb_{index}_{name.split('.')[-1][:32]}"
            parameters = tool['parameters']
            properties = {param: {'type': 'string', 'description': schema.get('description', param)}
                          for param, schema in parameters['properties'].items()}
            self.claude_names[alias] = name
            self.claude_schemas[alias] = {
                'name': alias,
                'description': name + ': ' + tool['description'].strip()[:1600],
                'parameters': {'type': 'object', 'properties': properties,
                               'required': parameters.get('required', []), 'additionalProperties': False},
            }
        self.claude_prompt = (
            "Today's date is Thursday, 2023-11-30 and the current time is 00:00:00. "
            f'Use only the listed task tools to operate the fresh simulated database. '
            f'Each tool accepts string arguments. You have at most {max_calls} calls. '
            'When the requested operation is done, give a brief final response.')
        if identity.get('tool_catalog') == 'typed':
            if not self.claude_schemas:
                raise ValueError('WorkBench typed catalog needs native tool schemas')
            self.schemas = self.claude_schemas
            self.system_prompt = self.claude_prompt
        if identity.get('report_remaining_calls'):
            hint = ' Each tool reply gives the remaining task-tool budget. When it reaches zero, return your final answer.'
            self.system_prompt += hint
            self.claude_prompt += hint

    def call(self, body):
        if set(body) == {'name', 'arguments'} and body['name'] in self.claude_names:
            alias = body['name']
            args = body['arguments']
            schema = self.claude_schemas[alias]['parameters']
            if (not isinstance(args, dict) or set(args) - schema['properties'].keys()
                    or set(schema['required']) - args.keys()):
                raise ValueError('WorkBench tool arguments differ from the native schema')
            body = {'name': 'workbench_call', 'arguments': {
                'tool_name': self.claude_names[alias], 'arguments': args}}
        args = body.get('arguments')
        if (set(body) != {'name', 'arguments'} or body['name'] != 'workbench_call'
                or not isinstance(args, dict) or set(args) != {'tool_name', 'arguments'}
                or not isinstance(args['tool_name'], str) or not args['tool_name']
                or not isinstance(args['arguments'], dict)
                or any(not isinstance(k, str) or not isinstance(v, str)
                       for k, v in args['arguments'].items())):
            raise ValueError('WorkBench exposes only native calls with string keyword arguments')
        request = {'operation': 'call', 'name': args['tool_name'], 'arguments': args['arguments']}
        with self.lock:
            if self.error:
                return {'error': self.error}
            if len(self.records) >= self.max_calls:
                self.error = 'WorkBench tool call limit exceeded'
                return {'error': self.error}
            try:
                response = self.session.request(request)
            except Exception as exc:
                self.error = type(exc).__name__
                raise
            # Native tool errors are legitimate observations; transport failures are not scores.
            self.records.append({'type': 'WorkBenchTool', 'request': args, 'response': response})
            if self.identity.get('report_remaining_calls'):
                return {**response, 'remaining_task_tool_calls': self.max_calls - len(self.records)}
            return response


class WorkBenchEnvironment:
    task_environments = ('workbench',)

    def __init__(self, services):
        self.config = dict(services.config)
        self.directory = Path(services.directory) / 'environment-workbench'
        self.sequence = 0
        self.tasks = {}
        self.max_calls = self.config.get('max_tool_calls', 48)
        if type(self.max_calls) is not int or self.max_calls < 1:
            raise ValueError('WorkBench max_tool_calls must be a positive integer')
        if type(self.config.get('report_remaining_calls', False)) is not bool:
            raise ValueError('WorkBench report_remaining_calls must be boolean')
        self.claude_transport = self.config.get('claude_transport', 'shell')
        if self.claude_transport not in ('shell', 'mcp'):
            raise ValueError('WorkBench claude_transport must be shell or mcp')
        self.tool_catalog = self.config.get('tool_catalog', 'generic')
        if self.tool_catalog not in ('generic', 'typed'):
            raise ValueError('WorkBench tool_catalog must be generic or typed')

    def _check_assets(self):
        actual = {str(p.relative_to(self.assets)): p for p in self.assets.rglob('*')
                  if p.is_file() and '__pycache__' not in p.parts}
        expected = self.config.get('native_files', {})
        if (not expected or set(actual) != set(expected)
                or any(p.is_symlink() or digest(p) != expected[name] for name, p in actual.items())):
            raise ValueError('WorkBench source differs from the frozen native file manifest')

    def _start(self, benchmark, directory):
        from flashrsi.benchmarks.workbench import DATABASE_FILES
        for name in DATABASE_FILES:
            dest = directory / 'data' / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(benchmark._data_root / name, dest)
        return NativeProcess(self.python, self.script, {'upstream': str(self.assets)}, directory)

    def _native_catalog(self):
        code = (
            'import json,sys;sys.path.insert(0,sys.argv[1]);'
            'from src.tools.toolkits import all_tools;'
            'from src.tools.tool import tool_to_openai_schema;'
            'print(json.dumps([tool_to_openai_schema(t)["function"] for t in all_tools]))'
        )
        with TemporaryDirectory(prefix='trustrsi-workbench-catalog-') as directory:
            result = subprocess.run([str(self.python), '-I', '-B', '-c', code, str(self.assets)],
                                    cwd=directory, check=True, capture_output=True, timeout=45,
                                    env={key: os.environ[key] for key in ('PATH', 'LANG') if key in os.environ})
        catalog = json.loads(result.stdout)
        if not catalog or len({tool['name'] for tool in catalog}) != len(catalog):
            raise ValueError('WorkBench native catalog must contain distinct tools')
        return catalog

    def prepare(self, tasks):
        from flashrsi.benchmarks.workbench import WorkBench, REVISION
        from flashrsi.integrations import _workbench_process
        self.assets = Path(self.config['assets']).resolve()
        self.python = Path(self.config['python'])
        self.script = Path(_workbench_process.__file__)
        self._check_assets()
        needs_native_catalog = self.claude_transport == 'mcp' or self.tool_catalog == 'typed'
        self.catalog = self._native_catalog() if needs_native_catalog else ()
        candidates = {}
        for root in self.config['data_paths']:
            benchmark = WorkBench({'name': 'workbench', 'data_path': root,
                                  '_prepared_root': str(self.assets),
                                  'split': {'train': 1, 'dev': 0, 'test': 0}})
            for pool in benchmark.load().values():
                for task in pool:
                    if task.task_id in candidates:
                        raise ValueError('WorkBench task occurs in more than one frozen data directory')
                    candidates[task.task_id] = (task, benchmark)
        for task in tasks:
            native, benchmark = candidates[task.task_id]
            if (native.question != task.question
                    or any(native.metadata[k] != task.metadata[k]
                           for k in ('task_checksum', 'data_checksum'))):
                raise ValueError('WorkBench task differs from the frozen native row')
            self.tasks[task.task_id] = benchmark
        self.identity = {'revision': REVISION, 'ground_truth_version': 'v2',
                         'implementation_sha256': digest(Path(__file__)),
                         'process_sha256': digest(self.script),
                         'max_tool_calls': self.max_calls,
                         'claude_transport': self.claude_transport,
                         'tool_catalog': self.tool_catalog,
                         'native_files': dict(self.config['native_files'])}
        if self.config.get('report_remaining_calls'):
            self.identity['report_remaining_calls'] = True
        # Fail before any model call if native dependencies or databases cannot load.
        for benchmark in {id(b): b for b in self.tasks.values()}.values():
            with TemporaryDirectory(prefix='trustrsi-workbench-preflight-') as temp:
                session = self._start(benchmark, Path(temp))
                try:
                    if not isinstance(session.initial.get('tools'), str) or not session.initial['tools']:
                        raise ValueError('Native WorkBench returned no tools')
                finally:
                    session.close()
        return {'status': 'prepared', 'model_calls': 0, 'tasks': len(self.tasks), **self.identity}

    async def run(self, agent, task):
        from flashrsi.benchmarks.workbench import METRICS
        benchmark = self.tasks[task.task_id]
        self._check_assets()
        if any(digest(benchmark._data_root / name) != checksum
               for name, checksum in benchmark._file_checksums.items()):
            raise ValueError('WorkBench data changed after preparation')
        self.sequence += 1
        sequence = self.sequence
        with TemporaryDirectory(prefix='trustrsi-workbench-') as temp:
            pending = asyncio.create_task(asyncio.to_thread(self._start, benchmark, Path(temp)))
            try:
                session = await asyncio.shield(pending)
            except asyncio.CancelledError:
                session = await pending
                await asyncio.to_thread(session.close)
                raise
            tools = WorkBenchTools(session, self.identity, self.max_calls, self.catalog)
            try:
                result = await run_with_tools(agent, task.question, tools)
                if tools.error:
                    raise RuntimeError('WorkBench tool execution failed: ' + tools.error)
                if result.status != 'finished':
                    raise RuntimeError('Native WorkBench agent did not finish')
                reference = ast.literal_eval(benchmark._rows_by_id[task.task_id]['outcome'])
                score = await asyncio.to_thread(session.request, {'operation': 'grade', 'reference': reference})
            except Exception as exc:
                self.directory.mkdir(parents=True, exist_ok=True)
                write_json(self.directory / f'{sequence:06d}.json',
                           {'status': 'failed', 'error_type': type(exc).__name__,
                            'tool_error': tools.error, 'task_id': task.task_id,
                            'snapshot_id': agent.snapshot.id, 'tools': tools.records,
                            'runtime': self.identity})
                raise
            finally:
                await asyncio.to_thread(session.close)
        metrics = score.get('metrics', {})
        if ('error' in score or set(metrics) != set(METRICS)
                or any(type(v) not in (int, float) or v not in (0, 1) for v in metrics.values())
                or metrics['correct'] + metrics['unwanted_side_effects'] > 1
                or not isinstance(score.get('actions'), list)):
            raise ValueError('Invalid native WorkBench host grade')
        event = {'type': 'WorkBenchVerifier', 'task_id': task.task_id,
                 'task_checksum': task.metadata['task_checksum'],
                 'data_checksum': task.metadata['data_checksum'], 'snapshot_id': agent.snapshot.id,
                 'revision': self.identity['revision'], 'ground_truth_version': 'v2', **score}
        self.directory.mkdir(parents=True, exist_ok=True)
        write_json(self.directory / f'{sequence:06d}.json',
                   {'snapshot_id': agent.snapshot.id, 'event': event,
                    'tools': tools.records, 'runtime': self.identity})
        messages = tuple(m for m in result.messages if m.get('type') not in ('WorkBenchVerifier', 'WorkBenchTool'))
        return replace(result, messages=(*messages, *tools.records, event))


SPEC = PluginSpec('workbench-native-runtime', 'environment', WorkBenchEnvironment,
                  (), ('T1',), ('S1', 'S4'), ('frozen_task_assets', 'isolated_environment'),
                  scope='Original task-local database actions and native WorkBench grade; unchanged Agent.run',
                  optional_dependencies=('flashrsi',))
