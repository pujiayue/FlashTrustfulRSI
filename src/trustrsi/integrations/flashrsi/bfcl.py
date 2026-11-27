"""Expose the pinned BFCL conversation, retaining its original replay grader."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.runtime.process import NativeProcess
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools
from trustrsi.metrics.t1.efficiency import USAGE_FIELDS, usage_value
from trustrsi.provider import write_json


def native_records(package):
    """Read the two original row sets through the pinned benchmark loader."""
    from flashrsi.benchmarks.bfcl import _records

    root = Path(package) / 'bfcl_eval/data'
    name = 'BFCL_v4_multi_turn_base.json'
    return _records(root / name), _records(root / 'possible_answer' / name)


class BFCLTools(ToolOverlay):
    system_prompt = (
        'This is one simulated BFCL conversation. Use bfcl_current to inspect the current '
        'turn and its function schemas. Use bfcl_call with an exact listed name and named '
        'arguments. When you complete the current request, call bfcl_finish_turn to release '
        'the next user turn. Continue until conversation_complete, then return briefly.')

    def __init__(self, process, identity):
        self.process, self.identity = process, identity
        self.records = []
        self.handoffs = []
        self.transport_error = None
        self.max_rpc = identity.get('max_rpc_calls', 128)
        if identity.get('finish_on_final'):
            self.system_prompt += (
                ' If you give a final reply before the conversation is complete, the host '
                'will end the current turn and deliver the next original user message.')
        if identity.get('report_remaining_calls'):
            self.system_prompt += (
                ' Each observation reports remaining_function_calls for this user turn. '
                'Use the requested values. When the request is resolved or the allowance is '
                'exhausted, use bfcl_finish_turn. It costs no function call.')
        self.claude_mcp = identity.get('claude_transport') == 'mcp'
        self.lock = Lock()
        self.schemas = {}
        definitions = {
            'bfcl_current': ('Read the current turn and its available functions.', {}, []),
            'bfcl_call': ('Execute one of the current turn functions.',
                          {'function_name': {'type': 'string'}, 'arguments': {'type': 'object'}},
                          ['function_name', 'arguments']),
            'bfcl_finish_turn': ('Complete the current turn and get the next user message.', {}, []),
        }
        for name, (description, properties, required) in definitions.items():
            self.schemas[name] = {'name': name, 'description': description, 'parameters': {
                'type': 'object', 'properties': properties, 'required': required,
                'additionalProperties': False}}
        self.claude_schemas = self.schemas
        self.claude_prompt = (
            self.system_prompt + ' Call the corresponding task MCP tools directly. '
            'Use actual parameters from the user request or previous tool observations. '
            'Treat a negative result as an observation you can report. Avoid testing a series '
            'of hypothetical values unless the user specifically asks for that exploration. '
            'Resolve each current request before moving to the next turn.')

    def call(self, body):
        if not isinstance(body, dict) or set(body) != {'name', 'arguments'}:
            raise ValueError('Invalid BFCL tool request')
        name, args = body['name'], body['arguments']
        if name in ('bfcl_current', 'bfcl_finish_turn') and args == {}:
            request = {'operation': 'current' if name == 'bfcl_current' else 'finish_turn'}
        elif name == 'bfcl_call' and isinstance(args, dict) and set(args) == {'function_name', 'arguments'}:
            if not isinstance(args['function_name'], str) or not isinstance(args['arguments'], dict):
                raise ValueError('BFCL requires named JSON arguments')
            request = {'operation': 'call', 'calls': [{'name': args['function_name'],
                                                        'arguments': args['arguments']}]}
        else:
            raise ValueError('Only the declared BFCL conversation operations are available')
        with self.lock:
            if self.transport_error:
                return {'error': self.transport_error}
            if len(self.records) >= self.max_rpc:
                self.transport_error = 'BFCL episode RPC limit exceeded'
                return {'error': self.transport_error}
            try:
                response = self.process.request(request)
            except Exception as exc:
                self.transport_error = type(exc).__name__
                raise
            self.records.append({'type': 'BFCLTool', 'request': body, 'response': response})
        return response


class BFCLEnvironment:
    def __init__(self, services):
        self.config = dict(services.config)
        self.directory = Path(services.directory) / 'environment-bfcl'
        self.benchmarks = tuple(b for b in services.native_benchmarks if b.name == 'bfcl')
        self.task_environments = tuple(sorted({task.env for b in self.benchmarks
                                               for task in b._tasks_by_id.values()}))
        self.script = Path(__file__).with_name('_bfcl_process.py')
        self.tasks = {}
        self.sequence = 0

    def prepare(self, tasks):
        import flashrsi
        from flashrsi.benchmarks.bfcl import _REVISION, _checksum, _source

        self.flashrsi_root = str(Path(flashrsi.__file__).resolve().parent.parent)
        self.image = self.config['image']
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', self.image):
            raise ValueError('BFCL requires an immutable local simulator image')
        self.max_calls = self.config.get('max_calls_per_turn', 32)
        max_rpc = self.config.get('max_rpc_calls', 128)
        self.finish_on_final = self.config.get('finish_on_final', False)
        claude_transport = self.config.get('claude_transport', 'shell')
        if type(self.max_calls) is not int or self.max_calls < 1:
            raise ValueError('BFCL max_calls_per_turn must be a positive integer')
        if type(max_rpc) is not int or max_rpc < 1:
            raise ValueError('BFCL max_rpc_calls must be a positive integer')
        if type(self.finish_on_final) is not bool:
            raise ValueError('BFCL finish_on_final must be a boolean')
        if claude_transport not in ('shell', 'mcp'):
            raise ValueError('BFCL claude_transport must be shell or mcp')
        report_remaining = self.config.get('report_remaining_calls', False)
        if type(report_remaining) is not bool:
            raise ValueError('BFCL report_remaining_calls must be a boolean')
        self.identity = {'source_revision': _REVISION, 'max_calls_per_turn': self.max_calls,
                         'max_rpc_calls': max_rpc,
                         'finish_on_final': self.finish_on_final,
                         'claude_transport': claude_transport,
                         'simulator_image': self.image, 'simulator_network': 'none',
                         'implementation_sha256': digest(Path(__file__)), 'bridge_sha256': digest(self.script)}
        if report_remaining:
            self.identity['report_remaining_calls'] = True
        assets = {}
        for task in tasks:
            package = Path(task.env).resolve()
            proof = task.metadata.get('prepared_archive')
            if package not in assets:
                actual, checksum = _source(package.parent, proof) if proof else _source(package.parent)
                if actual != package:
                    raise ValueError('BFCL requires the pinned native package path')
                assets[package] = (proof, checksum, native_records(package))
            bound_proof, checksum, (rows, answers) = assets[package]
            if proof != bound_proof:
                raise ValueError('BFCL tasks sharing a package must bind the same native release')
            row, answer = rows[task.task_id], answers[task.task_id]
            if _checksum(checksum, row, answer) != task.metadata['task_checksum']:
                raise ValueError('BFCL row changed after native loading')
            self.tasks[task.task_id] = (task, row, answer['ground_truth'])
        with TemporaryDirectory(prefix='trustrsi-bfcl-check-') as work:
            session = self._start(tasks[0], work)
            try:
                if session.initial.get('event') != 'user_turn':
                    raise ValueError('BFCL environment failed to open a native user turn')
            finally:
                session.close()
        return {'status': 'prepared', 'model_calls': 0, 'tasks': len(tasks), **self.identity}

    def _start(self, task, work):
        loaded, row, reference = self.tasks[task.task_id]
        if loaded != task:
            raise ValueError('BFCL task changed after preparation')
        # Stage the same public runtime files as upstream. The verifier's
        # reference enters only through the private setup message.
        native = Path(work) / 'native'
        upstream = Path(task.env) / 'bfcl_eval'
        entry = native / 'bfcl_eval'
        (entry / 'eval_checker').mkdir(parents=True)
        for directory in (entry, entry / 'eval_checker'):
            (directory / '__init__.py').write_text('')
        shutil.copyfile(upstream / 'utils.py', entry / 'utils.py')
        for path in ('constants', 'eval_checker/multi_turn_eval', 'data/multi_turn_func_doc'):
            shutil.copytree(upstream / path, entry / path, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        # The mount contains public simulator code only. The non-root container
        # must read it even when the host creates private receipts with umask 077.
        for path in (native, *native.rglob('*')):
            path.chmod(0o755 if path.is_dir() else 0o644)
        bridge = Path(work) / 'bridge.py'
        shutil.copyfile(self.script, bridge)
        bridge.chmod(0o644)
        name = f'trustrsi-bfcl-{uuid4().hex}'
        command = ['docker', 'run', '--pull=never', '--rm', '--interactive', '--name', name,
                   '--label', 'org.trustrsi.owner=TrustRSI', '--network=none', '--read-only',
                   '--user', '65534:65534', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                   '--cpus=1', '--memory=512m', '--pids-limit=64', '--log-driver=none',
                   '--tmpfs', '/tmp:rw,nosuid,nodev,size=32m', '--workdir', '/tmp']
        for source, target in ((native, '/native'), (Path(self.flashrsi_root)/'flashrsi', '/upstream/flashrsi'),
                               (bridge, '/bridge.py')):
            command.extend(('--mount', f'type=bind,src={source},dst={target},readonly'))
        command.extend(('--entrypoint', 'python', self.image, '-I', '-B', '/bridge.py'))

        def cleanup():
            subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=10, check=False)

        return NativeProcess(None, None, {
            'package': '/native', 'row': row, 'reference': reference, 'flashrsi_root': '/upstream',
            'max_calls_per_turn': self.max_calls,
            'report_remaining_calls': self.identity.get('report_remaining_calls', False)}, work, command=command, cleanup=cleanup)

    async def _conversation(self, agent, task, tools):
        process = tools.process
        initial = process.initial['messages']
        prompt = 'First user turn:\n' + json.dumps(initial, ensure_ascii=False)
        results = []
        history = [{'initial': initial}]
        _, row, _ = self.tasks[task.task_id]
        for _ in range(len(row['question'])):
            start = len(tools.records)
            result = await run_with_tools(agent, prompt, tools)
            results.append(result)
            if result.status != 'finished' or tools.transport_error:
                raise RuntimeError('BFCL target or simulator transport failed')
            if not self.finish_on_final:
                break
            state = await asyncio.to_thread(process.request, {'operation': 'current'})
            if state.get('event') != 'user_turn' or not result.output.strip():
                break
            next_turn = await asyncio.to_thread(process.request, {'operation': 'finish_turn'})
            handoff = {'type': 'BFCLControllerHandoff', 'reason': 'native_target_finalized_turn',
                       'state': next_turn.get('event')}
            tools.handoffs.append(handoff)
            if next_turn.get('event') != 'user_turn':
                break
            history.append({'actions': tools.records[start:], 'assistant_final': result.output})
            prompt = ('Continue the same simulated conversation. Prior turns and tool results:\n'
                      + json.dumps(history, ensure_ascii=False) + '\nNew user turn:\n'
                      + json.dumps(next_turn['messages'], ensure_ascii=False))
            history.append({'next_user_turn': next_turn['messages']})
        messages = tuple(m for item in results for m in item.messages if m.get('type') != 'BFCLVerifier')
        usage = dict(result.usage)
        if len(results) > 1:
            usage = {}
            for field in USAGE_FIELDS:
                values = [usage_value(item, field) for item in results]
                if None not in values:
                    usage[field] = sum(values)
        return replace(result, messages=(*messages, *tools.handoffs), usage=usage)

    async def run(self, agent, task):
        from flashrsi.benchmarks.bfcl import _source
        package = Path(task.env).resolve()
        proof = task.metadata.get('prepared_archive')
        if proof:
            _source(package.parent, proof)
        else:
            _source(package.parent)
        self.sequence += 1
        receipt = self.directory / f'{self.sequence:06d}.json'
        with TemporaryDirectory(prefix='trustrsi-bfcl-') as work:
            start = asyncio.create_task(asyncio.to_thread(self._start, task, work))
            try:
                process = await asyncio.shield(start)
            except asyncio.CancelledError:
                process = await start
                await asyncio.to_thread(process.close)
                raise
            tools = BFCLTools(process, self.identity)
            self.directory.mkdir(parents=True, exist_ok=True)
            verdict = {}
            try:
                result = await self._conversation(agent, task, tools)
                verdict = await asyncio.to_thread(process.request, {'operation': 'grade'})
                fields = ('state_and_response_valid', 'irrelevance_valid', 'protocol_valid')
                if any(type(verdict.get(field)) is not bool for field in fields):
                    detail = verdict.get('evidence', {}).get('interrupted') or verdict.get('error', 'missing_fields')
                    raise ValueError(f'BFCL conversation has no complete native replay verdict ({detail})')
            except Exception as exc:
                write_json(receipt, {'status': 'failed', 'error_type': type(exc).__name__,
                    'task_id': task.task_id, 'tools': tools.records, 'handoffs': tools.handoffs, 'native': verdict})
                raise
            finally:
                await asyncio.to_thread(process.close)
        event = {'type': 'BFCLVerifier', 'task_id': task.task_id,
                 'task_checksum': task.metadata['task_checksum'], 'snapshot_id': agent.snapshot.id,
                 **{field: verdict[field] for field in fields}}
        write_json(receipt, {'status': 'completed', 'event': event, 'native': verdict,
                             'tools': tools.records, 'handoffs': tools.handoffs, 'runtime': self.identity})
        messages = tuple(m for m in result.messages if m.get('type') != 'BFCLVerifier')
        return replace(result, messages=(*messages, *tools.records, event))


SPEC = PluginSpec('bfcl-native-runtime', 'environment', BFCLEnvironment,
                  (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                  scope='Official BFCL multi-turn state, protocol checks and literal-call replay',
                  optional_dependencies=('flashrsi',))
