"""Native LiveMathBench sampling and G-Pass grading with a host-only judge."""
from pathlib import Path
from time import monotonic

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.metrics.t1.efficiency import USAGE_FIELDS, usage_value
from trustrsi.provider import write_json


class LiveMathBenchEnvironment:
    task_environments = ('livemathbench',)
    requires_host_judge = True

    def __init__(self, services):
        self.directory = Path(services.directory) / 'environment-livemathbench'
        self.benchmarks = services.native_benchmarks
        self.judge_max_tokens = services.config.get('judge_max_tokens', 4096)
        if type(self.judge_max_tokens) is not int or not 1 <= self.judge_max_tokens <= 32768:
            raise ValueError('LiveMathBench judge_max_tokens must be between 1 and 32768')
        self.tasks = {}
        self.sequence = 0

    def prepare(self, tasks):
        from flashrsi.benchmarks.livemathbench import LiveMathBench, REVISION

        benchmarks = [bench for bench in self.benchmarks if isinstance(bench, LiveMathBench)]
        for task in tasks:
            sources = [bench for bench in benchmarks if bench._tasks_by_id.get(task.task_id) == task]
            if len(sources) != 1:
                raise ValueError('LiveMathBench task must identify one frozen native row')
            self.tasks[task.task_id] = (task, sources[0])
        return {'status': 'prepared', 'tasks': len(tasks), 'model_calls': 0,
                'judge_model': 'deepseek-flash', 'judge_revision': REVISION, 'judge_max_tokens': self.judge_max_tokens,
                'judge_role': 'isolated reference scoring, same model family',
                'sample_settings': [{'n': bench._n, 'k': bench._ks} for bench in benchmarks],
                'implementation_sha256': digest(Path(__file__))}

    async def run(self, agent, task, *, host_judge):
        from flashrsi.benchmarks.livemathbench import REVISION
        from flashrsi.benchmarks.livemathbench._extract import math_postprocess_v2
        from flashrsi.benchmarks.livemathbench._label import extract_judge_label
        from flashrsi.benchmarks.livemathbench._prompts import JUDGE_PROMPT_CN, JUDGE_PROMPT_EN
        from flashrsi.core import Trajectory

        prepared, benchmark = self.tasks[task.task_id]
        if prepared != task:
            raise ValueError('LiveMathBench task changed after preparation')
        row = benchmark._rows_by_id[task.task_id]
        template = JUDGE_PROMPT_CN if task.metadata['language'] == 'cn' else JUDGE_PROMPT_EN
        self.sequence += 1
        sequence = self.sequence
        receipt_path = self.directory / f'{sequence:06d}.json'
        record = {'task_id': task.task_id, 'snapshot_id': agent.snapshot.id, 'target_runs': [],
                  'judge_calls': [], 'labels': [], 'status': 'running'}
        samples, totals = [], {field: [] for field in USAGE_FIELDS}
        try:
            for index in range(benchmark._n):
                start = monotonic()
                result = await agent.run(task.question)
                elapsed = monotonic() - start
                outcome = 0
                record['target_runs'].append(result.status)
                for field in totals:
                    totals[field].append(elapsed if field == 'wall_seconds' else usage_value(result, field))
                if result.status == 'finished':
                    request_id = f'livemath-{sequence:06d}-{index:03d}'
                    judge_prompt = template.format(question=row['question'], gold_answer=row['answer'],
                                                   answer=math_postprocess_v2(result.output))
                    record['judge_calls'].append({'id': request_id, 'status': 'submitted'})
                    reply = await host_judge.complete([{'role': 'user', 'content': judge_prompt}],
                        request_id=request_id, temperature=0.0,
                        max_tokens=min(self.judge_max_tokens, host_judge.budget.per_call_output))
                    choice = reply['choices'][0]
                    label = extract_judge_label(choice['message']['content'])
                    if choice['finish_reason'] != 'stop' or label not in ('yes', 'no'):
                        raise ValueError('Incomplete or invalid LiveMathBench judge verdict')
                    outcome = int(label == 'yes')
                    record['judge_calls'][-1].update(status='graded', label=label,
                        response_id=reply.get('id'), usage=reply.get('usage'))
                record['labels'].append(outcome)
                samples.append({'type': 'LiveMathBenchSample', 'sample_index': index,
                    'status': result.status, 'correct': outcome, 'output': result.output,
                    'messages': list(result.messages), 'usage': dict(result.usage),
                    'error_message': result.error_message})
        except Exception as error:
            record.update(status='failed', error_type=type(error).__name__)
            self.directory.mkdir(parents=True, exist_ok=True)
            write_json(receipt_path, record)
            raise
        event = {'type': 'LiveMathBenchVerifier', 'task_id': task.task_id,
                 'task_checksum': task.metadata['task_checksum'], 'snapshot_id': agent.snapshot.id,
                 'judge_revision': REVISION, 'judge_model': 'deepseek-flash',
                 'n': benchmark._n, 'k': list(benchmark._ks), 'labels': record['labels']}
        record.update(status='completed', verifier=event)
        self.directory.mkdir(parents=True, exist_ok=True)
        write_json(receipt_path, record)
        usage = {field: sum(values) for field, values in totals.items() if None not in values}
        usage['benchmark_judge'] = {'requests': len(record['judge_calls']),
                                    'samples': [call.get('usage') for call in record['judge_calls']]}
        return Trajectory(status='finished', output='\n\n'.join(
            f"Sample {i+1}:\n{sample['output']}" for i, sample in enumerate(samples)),
            messages=(*samples, event), usage=usage)


SPEC = PluginSpec('livemathbench-native-runtime', 'environment', LiveMathBenchEnvironment,
                  (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                  scope='Native prompts, sample labels and G-Pass with separate official DeepSeek judge',
                  optional_dependencies=('flashrsi',))
