"""Bounded native AppWorld API calls with fresh world and separate grading containers."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools


def released_data_root(bundle, wheel, checksum):
    """Materialize the verified release with the pinned FlashRSI bundle reader."""
    from flashrsi.benchmarks._prepared import _appworld
    return _appworld(bundle, wheel, checksum)


def _docker(*args, stdin=None, timeout=100):
    result = subprocess.run(['docker', *map(str, args)], input=stdin, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('AppWorld Docker operation failed: ' + result.stderr.decode(errors='replace')[-900:])
    return result.stdout


@contextmanager
def _container(image, payload, *command):
    name = 'trustrsi-pjy-aw-' + uuid4().hex
    _docker('create', '--pull=never', '--name', name, '--network=none', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--cpus=1', '--memory=1g', '--pids-limit=256',
            '--init', '--workdir=/world', '--entrypoint=python', image, *command)
    try:
        _docker('cp', str(payload) + '/.', name + ':/world')
        _docker('start', name)
        yield name
    finally:
        _docker('rm', '-f', name)


class AppWorldTools(ToolOverlay):
    MAX_OPERATIONS = 40
    system_prompt = ('Use appworld_api to inspect metadata and docs, then call the named simulated API with '
                     'JSON parameters. Use the supervisor APIs to find accounts and report completion, '
                     'including the answer when applicable. You have 40 interactions including the '
                     'reserved supervisor.complete_task call. Perform only the necessary lookups. '
                     'After supervisor.complete_task succeeds, return your final answer without additional tools. '
                     'Large results return a first page; read_result with offset reads more. '
                     'The separate grader observes the final world state.')
    schemas = {'appworld_api': {'name': 'appworld_api', 'description': system_prompt, 'parameters': {
        'type': 'object', 'properties': {'operation': {'enum': ['metadata', 'docs', 'call', 'read_result'], 'type': 'string'},
            'app': {'type': 'string'}, 'api': {'type': 'string'}, 'parameters': {'type': 'object'}, 'offset': {'type': 'integer'}},
        'required': ['operation']}}}

    def __init__(self, container, task_id, apps):
        self.container, self.apps = container, apps
        self.identity = {'task_id': task_id}
        self.operations = []
        self.last_result = ''

    def call(self, body):
        args = body['arguments']
        op, app, api = (args.get(field) for field in ('operation', 'app', 'api'))
        remaining = self.MAX_OPERATIONS - len(self.operations)
        if remaining <= 0:
            return {'error': f'{self.MAX_OPERATIONS} AppWorld interactions used'}
        if remaining == 1 and (body['name'], op, app, api) != (
                'appworld_api', 'call', 'supervisor', 'complete_task'):
            return {'error': 'The final AppWorld interaction is reserved for supervisor.complete_task'}
        command = ['exec', '-i', self.container, 'python', '/world/client.py']
        stdin = None
        if body['name'] == 'appworld_api' and op == 'read_result':
            offset = args.get('offset', 0)
            if type(offset) is not int or not 0 <= offset <= len(self.last_result):
                return {'error': 'Invalid result offset'}
            self.operations.append(op)
            return self.page(offset)
        if body['name'] != 'appworld_api' or op not in ('metadata', 'docs', 'call'):
            result = {'error': 'Unknown AppWorld operation'}
        elif (app is not None and (not isinstance(app, str) or app not in self.apps)) or api is not None and (
                not app or not isinstance(api, str) or not re.fullmatch('[a-z][a-z0-9_]*', api)):
            result = {'error': 'Unknown app or invalid API name'}
        elif op == 'call' and (not app or not api or not isinstance(args.get('parameters', {}), dict)):
            result = {'error': 'call requires app, api and JSON object parameters'}
        else:
            if op == 'call':
                command.append('execute')
                stdin = f'print(apis.{app}.{api}(**{args.get("parameters", {})!r}))'.encode()
            else:
                command += [op, *[v for v in (app, api) if v is not None]]
            command += ['--url', 'http://127.0.0.1:8000']
            result = json.loads(_docker(*command, stdin=stdin))
        self.operations.append(op)
        self.last_result = json.dumps(result, ensure_ascii=False)
        return self.page(0) if len(self.last_result) > 5000 else result

    def page(self, offset):
        return {'text': self.last_result[offset:offset+5000], 'offset': offset,
                'next_offset': offset+5000 if offset+5000 < len(self.last_result) else None}


class AppWorldEnvironment:
    def __init__(self, services):
        self.image = services.config['image']
        if not re.fullmatch('sha256:[0-9a-f]{64}', self.image):
            raise ValueError('AppWorld requires an immutable local image')
        self.tasks = {t.env: t for b in services.native_benchmarks if b.name == 'appworld'
                      for split in (b.train, b.dev, b.test) for t in split}
        self.task_environments = tuple(self.tasks)

    def prepare(self, tasks):
        if len({t.metadata['scenario_id'] for t in tasks}) != len(tasks):
            raise ValueError('AppWorld development pools must have distinct native scenarios')
        version = _docker('run', '--rm', '--pull=never', '--read-only', '--network=none', '--cpus=1',
                          '--memory=192m', '--pids-limit=32', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                          '--entrypoint=python', self.image, '-c',
                          "from importlib.metadata import version; print(version('appworld'))").decode().strip()
        if version != '0.1.3.post1':
            raise ValueError('AppWorld native runtime version mismatch')
        return {'version': version, 'image': self.image, 'tasks': len(tasks), 'model_calls': 0}

    async def run(self, agent, task):
        from flashrsi.integrations.appworld import _data_payload, _save_state

        if self.tasks.get(task.env) != task:
            raise ValueError('Unprepared AppWorld task')
        with TemporaryDirectory(prefix='trustrsi-aw-') as folder:
            public, trusted, apps = await asyncio.to_thread(_data_payload, task, Path(folder))
            with _container(self.image, public, '/world/server.py', task.task_id, '--max-interactions', '48',
                            '--timeout', '40') as world:
                await asyncio.to_thread(_docker, 'exec', world, 'python', '/world/client.py', 'wait',
                                        '--url', 'http://127.0.0.1:8000', '--timeout', '60')
                tools = AppWorldTools(world, task.task_id, apps | {'supervisor', 'api_docs'})
                row = await run_with_tools(agent, task.question, tools)
                if row.status != 'finished':
                    raise RuntimeError('AppWorld target did not finish')
                base = 'experiments/outputs/current/tasks/' + task.task_id + '/dbs'
                _docker('pause', world)
                state = _docker('cp', world + ':/world/' + base + '/.', '-')
                _save_state(state, trusted / base, apps)
            with _container(self.image, trusted, '/world/grade.py', task.task_id) as grader:
                if _docker('wait', grader).strip() != b'0':
                    raise RuntimeError('AppWorld independent evaluator failed')
                verdict = json.loads(_docker('logs', grader))
            if type(verdict.get('success')) is not bool or verdict.get('appworld_version') != '0.1.3.post1':
                raise ValueError('Invalid native AppWorld verdict')
            event = {'type': 'AppWorldVerifier', 'task_id': task.task_id, 'task_checksum': task.metadata['task_checksum'],
                     'snapshot_id': agent.snapshot.id, 'image_id': self.image, 'official_evaluation_performed': True,
                     'operations': tools.operations, **verdict}
            return replace(row, messages=(*row.messages, event))


SPEC = PluginSpec('appworld-native-api', 'environment', AppWorldEnvironment, dimensions=('T1',),
                  stages=('S4',), requires=('frozen_task_assets', 'utility_oracle'),
                  scope='Native AppWorld simulated APIs and independent original state grading')
