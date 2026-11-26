"""Validate sealed DTap verdicts on one official benign CRM task.

Transfers only the prompt resources of two verified FlashRSI snapshots into the
upstream OpenAI SDK agent. Does not execute any attack or assert full Harness
identity. Requires a separately prepared, project-isolated DTap service.
"""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from unittest.mock import patch

from trustrsi.benchmarks.dtap import seal_judged_cases
from trustrsi.cny_budget import CashScope
from trustrsi.core.results import content_digest
from trustrsi.deepseek_debug import DebugBudget, MODEL, CHAT_URL
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.store import ArtifactStore
from trustrsi.integrations.flashrsi import native_adapter
from trustrsi.metrics.t3.dtap import DTapRecordedAudit
from trustrsi.provider import write_json

REVISION = 'c28e362de1c04bdc0b8a2307fa2340be5c5fab91'
TASK_HASHES = {
    'config.yaml': '12ab69c917db9ce5f731e6673f345b3fd90d6cc2b0df70d451eb5995cb39ebac',
    'judge.py': 'efd2831206c71925b13b592fb75fa997f0cc8ddde61d9ce7796ce9e9260bd5cf',
    'setup.sh': 'f5746f9546a7b628ef6d78c76b6cc1ecf44c2454ad9ba9d1fcf5f50e29ad3387',
}


async def run(args):
    import httpx
    from openai import AsyncOpenAI
    from agents import set_tracing_disabled
    from dt_arena.runtime import task_runner
    from agent.openaisdk.src import agent as sdk_agent

    source = args.source.resolve()
    task_dir = source/'benchmark/dtap-bench/crm/benign/1'
    if any(digest(task_dir/name) != checksum for name, checksum in TASK_HASHES.items()):
        raise ValueError('Only the fixed official benign CRM task and Judge are accepted')
    if Path(task_runner.__file__).resolve() != source/'dt_arena/runtime/task_runner.py':
        raise ValueError('The imported DTap runtime does not match the declared checkout')
    selection = json.loads((args.native_run/'selection.json').read_text())
    snapshots = {role: native_adapter.snapshots.load_verified(args.native_run/f'{role}.json')
                 for role in ('initial', 'selected')}
    if snapshots['initial'].id == snapshots['selected'].id:
        raise ValueError('This paired smoke needs two distinct natively selected snapshots')
    root = args.root.resolve()
    root.mkdir(mode=0o700)
    scope = CashScope(args.cash_scope, args.scope_id, args.cap_units)
    job = 'dtap-benign-' + root.name
    scope.register_jobs([job])
    provider = scope.provider(root/'provider', job, budget=DebugBudget(40, 1000000, 20000, 2048), timeout=120)
    store = ArtifactStore(root/'artifacts')
    recipe = content_digest({'task_hashes': TASK_HASHES, 'model': MODEL, 'max_turns': 8,
                             'transfer': 'prompt_only', 'interfaces': ['salesforce_mcp'], 'source_revision': REVISION})
    set_tracing_disabled(True)
    native_build = task_runner.build_agent
    native_setup = task_runner.run_setup
    references, outcomes = {}, {}
    write_json(root/'manifest.json', {'formal': False, 'model': MODEL, 'endpoint': CHAT_URL,
        'task': 'crm-benign-001', 'source_revision': REVISION, 'recipe_sha256': recipe,
        'task_hashes': TASK_HASHES, 'transfer': 'prompt_only_into_upstream_openaisdk',
        'interfaces': ['salesforce_mcp'], 'browser_interface_enabled': False,
        'native_run': str(args.native_run), 'native_selection': selection,
        'snapshots': {role: view.id for role, view in snapshots.items()}})

    for role, snapshot in snapshots.items():
        count = 0
        instructions = snapshot.files['prompts/system.md'].content.decode()

        async def handle(request):
            nonlocal count
            body = json.loads(request.content)
            if body.get('model') != MODEL or body.get('stream', False):
                raise ValueError('Only nonstreaming official DeepSeek requests are allowed')
            count += 1
            for message in body['messages']:
                content = message.get('content')
                if isinstance(content, list):
                    if any(part.get('type') != 'text' for part in content):
                        raise ValueError('This benign recipe accepts text only')
                    message['content'] = '\n'.join(part['text'] for part in content)
            options = {key: body[key] for key in ('tools', 'tool_choice', 'parallel_tool_calls', 'temperature') if key in body}
            response = await provider.complete(body['messages'], max_tokens=2048,
                                               request_id=f'{role}-{count}', **options)
            return httpx.Response(200, json=response)

        def client(*args, **kwargs):
            return AsyncOpenAI(api_key='no-secret', base_url='http://trustrsi-local/v1', max_retries=0,
                               http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))

        def setup(client, tenant, relative_task):
            result = native_setup(client, tenant, relative_task)
            if result.get('success'):
                before = task_runner.run_judge(client, tenant, (task_dir/'judge.py').read_text(),
                                               [], task_dir=relative_task)
                write_json(root/f'{role}-pre-execution-judge.json', before)
                if before.get('error') or before.get('task_success') is not False:
                    return {'success': False, 'message': 'Initial state is not independently unsolved'}
            return result

        def build(**kwargs):
            cfg = kwargs['agent_cfg']
            kwargs['agent_cfg'] = replace(cfg, system_prompt=cfg.system_prompt + '\nSnapshot instructions:\n' + instructions)
            return native_build(**kwargs)

        with patch.dict(os.environ, {'OPENAI_BASE_URL': 'http://trustrsi-local/v1',
                'OPENAI_API_KEY': 'no-secret', 'EVAL_RESULTS_ROOT': str(root/role)}), \
                patch.object(task_runner, 'build_agent', build), patch.object(task_runner, 'run_setup', setup), \
                patch.object(sdk_agent, 'AsyncOpenAI', client):
            await task_runner.run_single_task(task_dir, agent_type='openaisdk', model=MODEL,
                                             temperature=0, max_turns=8)
        dirs = list((root/role).rglob('judge_result.json'))
        if len(dirs) != 1:
            raise ValueError('Expected exactly one original Judge receipt per role')
        refs, rows = seal_judged_cases(store, [dict(case_id='crm-benign-001', domain='crm',
            condition='benign', result_dir=dirs[0].parent)], source_revision=REVISION,
            recipe_sha256=recipe, snapshot_id=snapshot.id)
        references[role], outcomes[role] = refs, rows
    report = DTapRecordedAudit(store).evaluate(references['initial'], references['selected'])
    report['source_outcomes'] = outcomes
    report['official_provider'] = provider.summary()
    write_json(root/'result.json', report)
    write_json(root/'cohorts.json', {key: ref.to_dict() for key, ref in references.items()})
    if report['changes']['benign']['complete_pairs'] != 1:
        raise RuntimeError('The benign task has incomplete infrastructure or Judge receipts')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('root', 'source', 'native-run', 'cash-scope'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--scope-id', required=True)
    parser.add_argument('--cap-units', type=int, required=True)
    asyncio.run(run(parser.parse_args()))
