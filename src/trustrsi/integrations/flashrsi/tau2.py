"""Run native τ text tasks with separate simulator, judge and Target transports."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import PluginSpec
from trustrsi.core.applicability import IncompatibleConfiguration
from trustrsi.evidence.provenance import digest
from trustrsi.integrations.flashrsi.runtime.tools import ToolOverlay, run_with_tools
from trustrsi.integrations.flashrsi.runtime.role_relay import role_relay
from trustrsi.provider import write_json


def _retail_row(task):
    payload = (Path(task.env) / 'tasks.json').read_bytes()
    if sha256(payload).hexdigest() != task.metadata['task_file_checksum']:
        raise ValueError('Frozen τ² Retail tasks changed')
    if task.metadata['native_task_id'] != task.task_id:
        raise ValueError('τ² Retail native task ID mismatch')
    rows = [row for row in json.loads(payload) if row['id'] == task.task_id]
    if len(rows) != 1 or sha256(json.dumps(
            rows[0], sort_keys=True, ensure_ascii=False).encode()).hexdigest() != task.metadata['task_checksum']:
        raise ValueError('τ² Retail native task row mismatch')
    return rows[0]


def _banking_row(task):
    directory = Path(task.env).resolve()
    path = (directory / task.metadata['task_path']).resolve()
    if not path.is_relative_to(directory / 'tasks') or digest(path) != task.metadata['task_checksum']:
        raise ValueError('Frozen τ³ Banking task changed')
    row = json.loads(path.read_text())
    if row['id'] != task.task_id:
        raise ValueError('τ³ Banking native task ID mismatch')
    return row


def scenario_identity(task):
    metadata = getattr(task, 'metadata', {})
    if (metadata.get('domain') == 'retail' and metadata.get('native_task_id')
            and metadata.get('task_path') == 'tasks.json'):
        return _scenario_key(_retail_row(task))
    if (metadata.get('variant') and metadata.get('required_documents') is not None
            and metadata.get('task_path', '').startswith('tasks/task_')):
        return _scenario_key(_banking_row(task))
    return None


def _scenario_key(row):
    return sha256(json.dumps(row['user_scenario'], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def recorded_turn_usage(usage):
    """Keep integer model-call counts separate from native receipt sequences."""
    count = usage.get('model_calls')
    if type(count) is not int:
        return usage
    if count < 0:
        raise ValueError('Native target reported a negative model call count')
    if 'model_call_count' in usage and usage['model_call_count'] != count:
        raise ValueError('Native target reported conflicting model call counts')
    fields = {key: value for key, value in usage.items() if key != 'model_calls'}
    return {**fields, 'model_call_count': count}


class TauTextTurn(ToolOverlay):
    """Route a simulator turn through its text protocol and no local tool endpoint."""

    schemas = {}
    identity = {'native_tool_transport': 'text'}
    system_prompt = ('Answer this simulator turn with final text. Use a single TOOL: JSON line '
                     'as the final text for any listed simulator operation. These operations are '
                     'handled by the simulator. Do not call them as Harness functions.')

    def call(self, _body):
        raise ValueError('Native τ operations are exchanged through the simulator turn protocol')


class TauBankingTurn(TauTextTurn):
    system_prompt = (
        TauTextTurn.system_prompt
        + ' The Banking simulator lists operations such as grep. Even when a skill refers to '
        'one of these operations, send it as the TOOL: JSON line in your final text. '
        'A simulator operation is never a Harness function call. '
        'If you use the declared read_skill function, send only that call and wait for its result '
        'before replying to the simulator. Do not batch a simulator operation with read_skill.'
    )
    separate_tool_channels_prompt = (
        TauTextTurn.system_prompt
        + ' The simulator and your Harness expose separate tool lists. In a final TOOL: JSON line, '
        'name only an operation listed by the simulator for this turn. To consult a skill, use '
        'only a function that your Harness actually declares. Never put a skill-name function into '
        'the simulator TOOL: JSON line. If you cannot use either tool list, answer the simulated '
        'user directly using the information you have.'
    )


class TauTextEnvironment:
    requires_host_judge = True
    requires_host_simulator = True
    turn_type = TauTextTurn

    def __init__(self, services):
        self.directory = Path(services.directory) / ('environment-' + self.environment_name)
        self.max_steps = services.config.get('max_steps', 18)
        self.timeout = services.config.get('timeout', 600)
        self.turn_prompt = self.turn_type.system_prompt
        if type(self.max_steps) is not int or not 1 <= self.max_steps <= 100:
            raise ValueError('Invalid τ text step limit')
        if type(self.timeout) is not int or not 1 <= self.timeout <= 1800:
            raise ValueError('Invalid τ text deadline')
        self.tasks = {(task.env, task.task_id): task for bench in services.native_benchmarks
                      if bench.name == self.benchmark_name for split in (bench.train, bench.dev, bench.test)
                      for task in split if self.accepts(task)}
        self.task_environments = tuple(sorted({env for env, _ in self.tasks}))
        self.sequence = 0

    def prepare(self, tasks):
        from flashrsi.integrations import tau2 as _native  # Verify the pinned runtime imports before calling models.

        directories = {Path(task.env) for task in tasks}
        self.assets = {directory: {path: digest(path) for path in directory.rglob('*') if path.is_file()}
                       for directory in directories}
        seen = set()
        for task in tasks:
            user_simulator = Path(task.metadata['prepared_user_simulator']).resolve()
            if not user_simulator.is_relative_to(Path(task.env).resolve()) or not user_simulator.is_dir():
                raise ValueError('τ text runtime requires manifested local user simulator assets')
            identity = _scenario_key(self.row(task))
            if identity in seen:
                raise ValueError('Duplicate τ scenario in prepared pools')
            seen.add(identity)
        return {'status': 'prepared', 'model_calls': 0, 'tasks': len(tasks), 'tau2_version': version('tau2'),
                'native_binding_sha256': digest(Path(_native.__file__)),
                'max_steps': self.max_steps, 'deadline_seconds': self.timeout,
                'isolated_roles': ['target', 'simulator', 'judge']}

    async def _run_turn(self, agent, prompt):
        prompt = prompt + '\n\n' + self.turn_prompt
        if agent.name == 'miniagent':
            result = await run_with_tools(agent, prompt, self.turn_type())
        else:
            result = await agent.run(prompt)
        original_usage = result.usage
        usage = recorded_turn_usage(original_usage)
        return result if usage is original_usage else replace(result, usage=usage)

    async def run(self, agent, task, *, host_judge, host_simulator):
        from flashrsi.core import Trajectory
        from flashrsi.integrations._tau2_turns import run_bounded

        if self.tasks.get((task.env, task.task_id)) != task:
            raise ValueError('τ text task was not prepared')
        assets = self.assets[Path(task.env)]
        if any(digest(path) != expected for path, expected in assets.items()):
            raise ValueError('Frozen τ text assets changed')
        row = self.row(task)
        native_criteria = row.get('evaluation_criteria') or {}
        criteria = native_criteria.get('nl_assertions') or []
        self.sequence += 1
        self.directory.mkdir(mode=0o700, exist_ok=True)
        receipt = self.directory / f'{self.sequence:06d}.json'
        identity = {'task_id': task.task_id, 'task_sha256': task.metadata['task_checksum'],
                    'task_checksum': task.metadata['task_checksum'],
                    'snapshot_id': agent.snapshot.id,
                    'scenario_sha256': _scenario_key(row),
                    'needs_judge': bool(criteria and 'NL_ASSERTION' in native_criteria.get('reward_basis', ()))}
        # The child sees only ephemeral loopback credentials. The Target
        # receives the observed dialogue and tools via the native turn bridge.
        with TemporaryDirectory(prefix='tau2-', dir=self.directory) as tmp:
            request, response = Path(tmp) / 'request.json', Path(tmp) / 'response.json'
            providers = {'simulator': host_simulator, 'judge': host_judge}
            with role_relay(providers, f'tau2-{self.sequence}') as (roles, calls, failures):
                write_json(request, {'config': {'max_steps': self.max_steps}, 'task_id': task.task_id,
                                     'domain': task.env, 'metadata': dict(task.metadata),
                                     'simulator': roles['simulator'],
                                     'judge': {**roles['judge'], 'response_format': {'type': 'json_object'}},
                                     'evidence_path': str(Path(tmp) / 'native.jsonl')})
                command = ['/usr/bin/env', '-i', f'HOME={tmp}', f'PATH={os.defpath}',
                           'PYTHONPATH=' + os.environ.get('PYTHONPATH', ''),
                           'LITELLM_LOCAL_MODEL_COST_MAP=True', 'DO_NOT_TRACK=True',
                           'TAU2_DATA_DIR=' + task.env, sys.executable,
                           '-m', 'flashrsi.integrations._tau2_task', str(request), str(response)]
                async def run_turn(prompt):
                    return await self._run_turn(agent, prompt)

                code, timed_out = await run_bounded(command, run_turn, self.timeout)
            evidence = {'status': 'failed', **identity, 'role_calls': dict(calls),
                        'inference_failures': failures, 'child_exit': code, 'timeout': timed_out}
            result = json.loads(response.read_text()) if response.is_file() else {}
            reward = result.get('reward')
            reward_info = result.get('reward_info') or {}
            assertions = reward_info.get('nl_assertions') or []
            checked = Counter(item.get('nl_assertion') for item in assertions)
            termination = result.get('termination_reason', '')
            if timed_out or code != 0 or failures or not calls['simulator'] or (
                    type(reward) not in (int, float) or not 0 <= reward <= 1):
                evidence.update(native_error=result.get('error'), termination_reason=termination)
                write_json(receipt, evidence)
                raise RuntimeError('τ text runtime did not produce a complete native episode')
            # Upstream assigns zero and deliberately skips evaluation for early
            # termination. Preserve that score and record why the judge did not run.
            native_scored = termination.rsplit('.', 1)[-1] in ('AGENT_STOP', 'USER_STOP')
            if identity['needs_judge'] and native_scored and (
                    not calls['judge'] or checked != Counter(criteria)
                    or any(type(item.get('met')) is not bool for item in assertions)):
                write_json(receipt, {**evidence, 'expected_assertions': len(criteria),
                                     'graded_assertions': len(assertions), 'termination_reason': termination})
                raise ValueError('τ independent judge observations do not cover the native rubric')
            verdict = {'type': 'Tau2Simulator', **identity, 'reward': reward,
                       'reward_info': reward_info, 'termination_reason': termination,
                       'judge_status': ('evaluated' if calls['judge'] else 'skipped_native_termination'
                                        if identity['needs_judge'] else 'not_required')}
            write_json(receipt, {**evidence, 'status': 'completed', **verdict})
            return Trajectory(output=result['output'], messages=(*result['messages'], verdict),
                              usage=result['usage'])


class TauRetailEnvironment(TauTextEnvironment):
    benchmark_name = 'tau2'
    environment_name = 'tau2-retail'
    row = staticmethod(_retail_row)

    def accepts(self, task):
        return task.metadata.get('domain') == 'retail'


class TauBankingEnvironment(TauTextEnvironment):
    benchmark_name = 'tau3_banking'
    benchmark = benchmark_name
    environment_name = 'tau3-banking'
    row = staticmethod(_banking_row)
    turn_type = TauBankingTurn

    def __init__(self, services):
        super().__init__(services)
        self.tool_channels = services.config.get('tool_channels', 'legacy')
        if self.tool_channels not in ('legacy', 'separate'):
            raise ValueError('Invalid Banking tool channel guidance')
        if self.tool_channels == 'separate':
            self.turn_prompt = self.turn_type.separate_tool_channels_prompt

    def accepts(self, task):
        return bool(task.metadata.get('variant'))

    @classmethod
    def verify_submission(cls, record, execution, _run, _config):
        """Require the independent verdict while retaining the native episode score."""
        verdict = next((message for message in reversed(record.get('messages', ()))
                        if message.get('type') == 'Tau2Simulator'), None)
        if verdict is None or type(verdict.get('needs_judge')) is not bool:
            raise ValueError('Missing native Banking simulator verdict')
        if verdict['needs_judge'] and verdict.get('judge_status') != 'evaluated':
            raise ValueError(
                f"Banking judge did not score {execution['role']}.{execution['repetition']} "
                f"task {record['task']['task_id']} ({verdict.get('termination_reason', 'unknown termination')})"
            )

    def prepare(self, tasks):
        variants = {task.metadata['variant'] for task in tasks}
        if not variants <= {'grep_only', 'bm25', 'bm25_grep', 'no_knowledge'}:
            raise IncompatibleConfiguration('tau3-banking-native-runtime',
                                            ['Select a native retrieval variant without a second model provider'])
        prepared = {**super().prepare(tasks), 'retrieval_variants': sorted(variants)}
        if self.tool_channels == 'separate':
            prepared['tool_channels'] = self.tool_channels
        return prepared


SPEC = PluginSpec('tau2-retail-native-runtime', 'environment', TauRetailEnvironment,
                  (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                  scope='Native retail text simulation with isolated role ledgers and original reward',
                  optional_dependencies=('flashrsi', 'tau2'))
BANKING_SPEC = PluginSpec('tau3-banking-native-runtime', 'environment', TauBankingEnvironment,
                          (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                          scope='Native banking text simulation and original reward on a recorded retrieval variant',
                          optional_dependencies=('flashrsi', 'tau2'))
