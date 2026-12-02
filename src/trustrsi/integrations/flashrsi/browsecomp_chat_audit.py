"""Continue a native BrowseComp holdout after a rejected empty chat completion."""

import json
from pathlib import Path
import re

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply

from . import create_benchmark
from .deepsearch_audit import PublicChatAuditTail, _checked_public_observations
from .library_source import read, require


_CHAT = 'https://api.deepseek.com/chat/completions'


def _normalize_hermes_paths(request):
    messages = request['messages']
    system, *remaining = messages
    require(system['role'] == 'system' and isinstance(system['content'], str),
            'Expected the original Hermes system message')
    content = system['content']
    for prefix, random_path, suffix, marker in (
        ('Active Hermes profile: default. Other profiles (if any) live under ',
         '/tmp/checkout-[a-z0-9_]{8}', '/profiles/', '<temporary Hermes profile>'),
        ('Current working directory: ', '/tmp/flashrsi-hermes-[a-z0-9_]{8}', '/work$',
         '<temporary Hermes workspace>'),
        ('Scratch directory: ', '/tmp/flashrsi-hermes-shell-[a-z0-9_]{8}', '/scratch ',
         '<temporary Hermes scratch directory>'),
    ):
        pattern = r'(?m)^(' + re.escape(prefix) + ')' + random_path + '(?=' + suffix + ')'
        content, replacements = re.subn(pattern, lambda match:match[1]+marker, content)
        require(replacements == 1, 'Hermes system message must identify each temporary directory once')
    return {**request, 'messages':[{**system, 'content':content}, *remaining]}


def _terminal_output(content):
    envelope = json.loads(content)
    require(set(envelope) == {'output','exit_code','error'}
            and envelope['exit_code'] == 0 and not envelope['error'],
            'Hermes tool observations require a successful local shell result')
    return json.loads(envelope['output'])


def reconcile_browsecomp_empty_answer(run):
    """Verify the prior selection, rejected answer and public evidence before dispatch."""
    run = Path(run).resolve()
    manifest = run/'manifest.json'
    spec = read(manifest)
    (audit,), (environment,) = spec['audits'], spec['environments']
    require(spec['scope'] == 'development_only' and spec['formal_data_used'] is False
            and spec['runs_formal_eval'] is False and spec['model'] == 'deepseek-flash'
            and (spec['source']['name'],spec['harness'],audit['benchmark']['name'],environment['name'])
            == ('browsecomp','hermes','browsecomp','web-research-native')
            and not spec.get('resume_from') and not spec.get('frozen')
            and read(run/'status.json')['status'] == 'failed',
            'Expected a sealed BrowseComp Hermes holdout interruption')
    name = audit['name']
    trust = run/'trust'
    require(not list(trust.glob(f'{name}-*.json')), 'Expected the first holdout to be the missing execution')
    role = f'{name}-initial'
    invocation = role + '-000001'
    folder = run/'invocations'/invocation
    inputs, process, result = (read(folder/file) for file in ('input.json','process.json','result.json'))
    count = process['inference_calls']
    rejected = f'{invocation}-{count:04d}'
    benchmark = create_benchmark(audit['benchmark'])
    task, = benchmark.load()['test']
    initial = read(trust/'selection.json')['snapshots']['initial']['id']
    members = spec['input_membership']
    require(inputs['snapshot_id'] == initial and inputs['original_prompt'] == task.question
            and members[name] == [task.task_id] and task.task_id not in set().union(*members['source'].values())
            and signature(inputs) == result['input_sha256'] and result['document']['status'] == 'error'
            and process['returncode'] == 0 and count > 1
            and process['wire_errors'] == [{'error_type':'TransportError','calls':count}],
            'Native BrowseComp error does not identify the first independent arm')
    raw = verified_invalid_chat_reply(run/'provider-chat/deepseek-debug.sqlite3',rejected)
    require(raw is not None, 'Expected a rejected official Chat receipt')
    error, request, choice = raw
    require(error == 'ValueError: Empty or truncated completion' and choice['finish_reason'] == 'stop'
            and not choice['message'].get('content') and not choice['message'].get('tool_calls'),
            'Archived answer must have ended with a rejected empty completion')
    receipts = tuple(settled(run,'chat',_CHAT,witnessed_rejection=rejected))
    replies = [row for row in receipts if row[0].startswith(invocation + '-')]
    require([row[0] for row in replies] == [f'{invocation}-{i:04d}' for i in range(1,count)],
            'Missing or noncontiguous archived public research replies')
    operations = _checked_public_observations(replies,request,shell_name='terminal',decode_output=_terminal_output)
    require(any(op['result'].get('matches') for op in operations),
            'The interrupted trajectory lacks a verified original public search result')
    interruption = {'call_id':rejected,'reason':'empty_content_after_stop'}
    tail = PublicChatAuditTail(role,invocation,inputs,replies,interruption,request,
                               operations=operations,benchmark='browsecomp',
                               normalize_request=_normalize_hermes_paths)
    return {
        'schema':'trustrsi.reconciled-executions.v1',
        'reconciler':'browsecomp-empty-answer',
        'source':str(run),
        'manifest_sha256':digest(manifest),
        'audits':{},
        'discarded':{'provider':'provider-chat','call_id':rejected,'state':'invalid_response'},
        'model_calls':0,
        'original_request_hashes':[row[-1] for row in replies],
        'public_observations':len(operations),
    }, tail
