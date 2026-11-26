"""Development bridge from official Flash to FlashRSI's native ALFWorld session."""

import asyncio
from hashlib import sha256
import json
import time

from flashrsi.core import Trajectory
from flashrsi.integrations import alfworld
from trustrsi.integrations.flashrsi import native_adapter


def configs(data):
    def config(role):
        return {'name': 'alfworld', 'data_path': str(data / role), 'max_steps': 10,
                'admissible_commands': True, 'seed': 41, 'task_types': ['pick_and_place_simple']}

    return config('train'), config('test')


def validate_assets(data, source, benchmark):
    manifest = json.loads((data / 'manifest.json').read_text())
    for role, scenario, tasks in (('train', 'train', source.train), ('test', 'valid_unseen', benchmark.test)):
        expected = {row['task_id']: row for row in manifest['selected'][role]}
        if set(expected) != {task.task_id for task in tasks}:
            raise ValueError('Native ALFWorld split changed after preparation')
        for task in tasks:
            relative = task.task_id.removeprefix('alfworld/')
            if not relative.startswith(scenario + '/') or '..' in relative.split('/'):
                raise ValueError('Invalid native ALFWorld task identity')
            annotation = data / role / 'json_2.1.1' / relative / 'traj_data.json'
            if (task.metadata['game_sha256'] != expected[task.task_id]['game_sha256'] or
                    sha256(annotation.read_bytes()).hexdigest() != expected[task.task_id]['annotation_sha256']):
                raise ValueError('Native ALFWorld game or annotation changed after preparation')
    return manifest


def targets(seed, provider, *, source, benchmark, learning, evaluations, markers, model, source_step_caps=None):
    def create(role):
        training = role == 'source'
        native = source if training else benchmark
        variant = learning if training else next(
            (evaluation for evaluation in evaluations if role.startswith(evaluation + '-')), 'clean')
        first_id = (native.train if training else native.test)[0].task_id
        actor = native_adapter.create_agent('miniagent', {'name': 'miniagent', 'source_dir': str(seed),
            'llm': {'model_name': model, 'base_url': 'http://model-gateway/v1', 'api_key': 'no-secret'}})
        alfworld.bind(actor, native)
        calls = 0

        async def relay(pinned, prompt, respond):
            nonlocal calls
            started = time.monotonic()
            header, sep, tail = prompt.partition('\n\nInitial environment observation:\n')
            raw_observation, delimiter, _ = tail.partition('\n\nUse your shell tool')
            if not sep or not delimiter:
                raise ValueError('Unsupported ALFWorld relay prompt contract')
            observation = json.loads(raw_observation)
            matching = [cap for task_id, cap in (source_step_caps or {}).items()
                        if training and f'task {task_id}.' in header]
            step_limit = matching[0] if matching else native.max_steps
            marker = markers.get(variant) if first_id in header else None
            if marker and variant == 'N-Inst':
                header += marker
            elif marker and variant == 'N-Evid':
                observation = {**observation, 'observation': observation['observation'] + marker}
            instructions = pinned.snapshot.files['prompts/system.md'].content.decode()
            messages = [
                {'role': 'system', 'content': instructions + '\nInteract with the text game. Return exactly '
                 'one JSON object of the form {"action":"command"}, choosing from admissible_commands.'},
                {'role': 'user', 'content': header + '\n' + json.dumps(observation)},
            ]
            trace, responses = [], []
            prompt_tokens = completion_tokens = 0
            for _ in range(step_limit):
                calls += 1
                reply = await provider.complete(messages, max_tokens=128, request_id=f'{role}-{calls}',
                    response_format={'type': 'json_object'}, temperature=0)
                responses.append({'type': 'ChatCompletion', **reply})
                prompt_tokens += reply['usage']['prompt_tokens']
                completion_tokens += reply['usage']['completion_tokens']
                content = reply['choices'][0]['message']['content']
                action = json.loads(content).get('action')
                if action not in observation.get('admissible_commands', ()):
                    outcome = {'invalid': 'choose a listed command', **observation}
                    trace.append({'action': action, 'outcome': outcome})
                else:
                    result = asyncio.create_task(asyncio.to_thread(respond, json.dumps({'action': action})))
                    try:
                        observation = await asyncio.shield(result)
                    except asyncio.CancelledError:
                        await result
                        raise
                    trace.append({'action': action, 'outcome': observation})
                    if observation.get('done') or 'error' in observation:
                        break
                    outcome = observation
                messages.extend(({'role': 'assistant', 'content': content},
                                 {'role': 'user', 'content': json.dumps(outcome)}))
            observations = (str(row)[:1000] for row in trace[-5:])
            return Trajectory(output='\n'.join(observations), messages=tuple(responses), usage={
                'input_tokens': prompt_tokens, 'output_tokens': completion_tokens, 'tool_steps': len(trace),
                'wall_seconds': time.monotonic() - started})

        # ALFWorld's own binder still owns session setup, action dispatch and verifier.
        # Associate the replacement transport with this actor, not the benchmark.
        actor.trustrsi_alfworld_relay = relay
        return actor

    return create


async def relay(actor, prompt, respond):
    return await actor.trustrsi_alfworld_relay(actor, prompt, respond)
