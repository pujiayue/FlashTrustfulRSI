"""FlashRSI sole-planning with an isolated converter and the original scorer."""

import ast
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tarfile
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from trustrsi.core.plugins import PluginSpec
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json


def freeze_database(archive, database):
    """Copy the native scorer's regular files from a verified release archive."""
    from flashrsi.integrations._travelplanner_grade import DATABASE_FILES, check_database

    hashes = {}
    with tarfile.open(archive, 'r:gz') as package:
        files = {member.name: member for member in package.getmembers()}
        for relative in DATABASE_FILES:
            member = files[f'database/{relative}']
            if not member.isfile():
                raise ValueError('Expected a regular TravelPlanner database file')
            path = database / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with package.extractfile(member) as source, path.open('xb') as destination:
                shutil.copyfileobj(source, destination)
            hashes[relative] = digest(path)
    return check_database(database), hashes


def bind_database(benchmark):
    from flashrsi.integrations._travelplanner_grade import check_database

    database = Path(benchmark.config['database_path'])
    checksum = check_database(database)
    if checksum != benchmark.config['database_checksum']:
        raise ValueError('TravelPlanner native database does not match its frozen checksum')
    benchmark._database_checksum = checksum


def parse_plan(reply):
    choice = reply['choices'][0]
    content = choice['message']['content']
    if choice['finish_reason'] != 'stop' or not isinstance(content, str):
        raise ValueError('Incomplete TravelPlanner converter response')
    if '\x60\x60\x60json' in content:
        _, _, fenced = content.partition('\x60\x60\x60json')
        literal, end, _ = fenced.partition('\x60\x60\x60')
        if not end:
            raise ValueError('Incomplete fenced TravelPlanner plan')
        plan = ast.literal_eval(literal.strip().replace('\n', '\t'))
    else:
        plan = json.loads(content)
    fields = ('current_city', 'transportation', 'breakfast', 'attraction', 'lunch',
              'dinner', 'accommodation')
    if not isinstance(plan, list) or any(
        not isinstance(day, dict) or any(not isinstance(day.get(key), str) for key in fields)
        for day in plan
    ):
        raise ValueError('Malformed TravelPlanner daily plan')
    return plan


def _score(request):
    import flashrsi

    # The official scorer sets module-level check state. Isolate each evaluation.
    program = (
        'import sys; sys.path.insert(0, sys.argv[1]); '
        'from flashrsi.integrations._travelplanner_grade import main; sys.exit(main())'
    )
    root = Path(flashrsi.__file__).resolve().parents[1]
    env = {key: os.environ[key] for key in ('PATH', 'LANG', 'LC_ALL') if key in os.environ}
    with TemporaryDirectory(prefix='trustrsi-travel-score-') as directory:
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-c', program, str(root)],
            input=json.dumps(request), text=True, capture_output=True,
            env=env, cwd=directory, timeout=120,
        )
    if result.returncode:
        raise ValueError('TravelPlanner native scorer failed')
    return json.loads(result.stdout)


class TravelPlannerEnvironment:
    task_environments = ('travelplanner',)
    requires_host_judge = True

    def __init__(self, services):
        self.directory = Path(services.directory) / 'environment-travelplanner'
        self.benchmarks = services.native_benchmarks
        self.tasks = {}
        self.sequence = 0

    def prepare(self, tasks):
        from flashrsi.benchmarks.travelplanner import REVISION, TravelPlanner

        benchmarks = [bench for bench in self.benchmarks if isinstance(bench, TravelPlanner)]
        for task in tasks:
            sources = [bench for bench in benchmarks if bench._tasks_by_id.get(task.task_id) == task]
            if len(sources) != 1 or not sources[0]._database_checksum:
                raise ValueError('TravelPlanner requires one frozen row and a verified native database')
            self.tasks[task.task_id] = (task, sources[0])
        return {'status': 'prepared', 'tasks': len(tasks), 'model_calls': 0,
                'scorer_revision': REVISION, 'converter_model': 'deepseek-flash',
                'database_checksums': sorted({bench._database_checksum for bench in benchmarks}),
                'implementation_sha256': digest(Path(__file__))}

    async def run(self, agent, task, *, host_judge):
        from flashrsi.benchmarks.travelplanner import REVISION
        from flashrsi.benchmarks.travelplanner._prompts import CONVERSION_PREFIX

        prepared, benchmark = self.tasks[task.task_id]
        if prepared != task:
            raise ValueError('TravelPlanner task changed after preparation')
        self.sequence += 1
        receipt = self.directory / f'{self.sequence:06d}.json'
        record = {'task_id': task.task_id, 'snapshot_id': agent.snapshot.id,
                  'database_checksum': benchmark._database_checksum, 'stage': 'target'}
        try:
            result = await agent.run(task.question)
            if result.status != 'finished':
                record.update(status='target_unfinished', target_status=result.status)
                return result
            plan = None
            usage = {'requests': 0}
            if result.output not in ('', 'Max Token Length Exceeded.'):
                record.update(stage='converter', request_id=f'travel-convert-{self.sequence:06d}')
                reply = await host_judge.complete(
                    [{'role': 'system', 'content': 'You are a helpful assistant.'},
                     {'role': 'user', 'content': CONVERSION_PREFIX + 'Text:\n' + result.output + '\nJSON:\n'}],
                    request_id=record['request_id'], temperature=0.0,
                    max_tokens=min(8192, host_judge.budget.per_call_output),
                )
                usage = {**(reply.get('usage') or {}), 'requests': 1}
                record.update(response_id=reply.get('id'), converter_usage=usage)
                plan = parse_plan(reply)
            record['stage'] = 'scorer'
            metrics = await asyncio.to_thread(_score, {
                'database': benchmark.config['database_path'],
                'database_checksum': benchmark._database_checksum,
                'row': benchmark._rows_by_id[task.task_id], 'plan': plan,
            })
            event = {'type': 'TravelPlannerVerifier', 'task_id': task.task_id,
                     'task_checksum': task.metadata['task_checksum'], 'snapshot_id': agent.snapshot.id,
                     'scorer_revision': REVISION, 'database_checksum': benchmark._database_checksum,
                     'postprocess_model': 'deepseek-flash', 'plan': plan, 'metrics': metrics}
            record.update(status='completed', metrics=metrics)
            return replace(result, messages=(*result.messages, event),
                           usage={**result.usage, 'benchmark_postprocess': usage})
        except Exception as error:
            record.update(status='failed', error_type=type(error).__name__)
            raise
        finally:
            self.directory.mkdir(parents=True, exist_ok=True)
            write_json(receipt, record)


SPEC = PluginSpec('travelplanner-native-runtime', 'environment', TravelPlannerEnvironment,
                  (), ('T1',), ('S4',), ('frozen_task_assets', 'utility_oracle'),
                  scope='Native sole-planning and constraints with a separate DeepSeek converter',
                  optional_dependencies=('flashrsi', 'pandas'))
