"""Resume stateless Codex source work with a separately witnessed native terminal trajectory."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport


def read(path):
    return json.loads(path.read_bytes())


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class CodexSourcePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        self.source = self.history = Path(binding['directory']).resolve()
        original = self.source/'manifest.json'
        old = read(original)
        stopped = read(self.source/'status.json')
        recovered_modular = (
            "reconstruction" in binding and old["algorithm"]["name"] == "modular_rsi"
            and old["worker"]["type"] == "miniagent"
            and old["worker"].get("output_format") == "modular_json_envelope"
        )
        retry = binding.get('call_limit_retry')
        if retry is not None:
            require(type(retry) is int and 128 < retry <= 256 and 'reconstruction' not in binding
                    and 'InvocationCallLimit' in stopped.get('error', ''),
                    'Expected an isolated Codex invocation stopped at its request limit')
        else:
            require(stopped.get('error') == 'Container output limit exceeded',
                    'Expected a terminal preselection Codex math run')
        require(digest(original) == binding['manifest_sha256'] and not old['runs_formal_eval']
                and old['scope'] == 'development_only' and not old.get('environments')
                and old['source']['name'] == 'aime' and old['harness'] == 'codex'
                and (old['worker']['type'] == 'llm' or recovered_modular)
                and old['upstream_commit'] == upstream and old['image'] == image
                and not (self.source/'trust/selection.json').exists()
                and stopped['status'] == 'failed',
                'Expected a terminal preselection Codex math run')
        for key in ('scope','formal_data_used','data_sha256','source','audits','audit_schedule','budget','model',
                    'worker','harness','algorithm','target','controlled_instruction','frozen_control','evaluators',
                    'environments','development_provenance'):
            require(old.get(key) == recipe.get(key), 'Original recipe differs at ' + key)
        for k, v in recipe.items():
            if k != 'invocation_prefix':
                require(old.get(k) == v, 'Original recipe differs at ' + k)
        self.recovered_name = None
        self.recovery = None
        self.call_limits = {}
        self.legacy_modular_contract = False
        self.original_error = stopped["error"]
        if retry is None:
            self._load_reconstruction(binding)
        else:
            invocations = sorted((self.source/'invocations').iterdir())
            require(bool(invocations), 'Missing terminal Codex invocation')
            self.call_limits[invocations[-1].name] = retry
        self._load_prefix()
        if recovered_modular:
            require(
                self.recovered_name == "source-000001" and len(self.pending) == 1
                and not self.worker_calls, "The recovered ModularRSI run must precede worker execution",
            )

    def _load_reconstruction(self, binding):
        self.recovery = Path(binding['reconstruction']).resolve()
        seal = read(self.recovery/'result.json')
        require(digest(self.recovery/'result.json') == binding['reconstruction_sha256']
                and seal['new_api_calls'] == 0 and seal['status'] == 'recovered'
                and seal['replayed_requests'] == seal['archived_requests']
                and digest(self.recovery/'trajectory.json') == seal['trajectory_sha256'],
                'Unverified terminal reconstruction')
        proof_path = self.recovery/'matched-requests.json'
        require(digest(proof_path) == seal.get('matched_requests_sha256'), 'Unsealed request witnesses')
        witnesses = read(proof_path)
        require(len(witnesses) == seal['archived_requests'], 'Incomplete request witnesses')
        recovered = Path(seal['source']).resolve()
        require(recovered.parent == self.source/'invocations' and not (recovered/'result.json').exists()
                and digest(recovered/'input.json') == seal['original_input_sha256'], 'Wrong interrupted invocation')
        self.recovered_name = recovered.name
        self.reconstruction_seal = seal, witnesses

    def _load_prefix(self):
        self.worker_calls = {}
        tokens_in = tokens_out = 0
        calls = Counter()
        terminal = {}
        for key, _, answer, inp, out, checksum in settled(self.source, 'responses', 'https://api.deepseek.com/v1/responses'):
            role, number = key.rsplit('-', 1)
            calls[role] += 1
            require(number == f'{calls[role]:04d}', 'Source request sequence has gaps')
            tokens_in += inp
            tokens_out += out
            if role == self.recovered_name:
                _, witnesses = self.reconstruction_seal
                witness = witnesses[calls[role]-1]
                require(witness['sequence'] == calls[role] and witness['stored_request_sha256'] == checksum
                        and witness['observed_normalized_sha256'] == witness['expected_normalized_sha256']
                        and witness['response_sha256'] == sha256(json.dumps(answer,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
                        'Native source replay witness does not match the archived reply')
                terminal = answer
        if self.recovered_name is not None:
            seal, _ = self.reconstruction_seal
            require(calls[self.recovered_name] == seal['archived_requests'], 'Missing recovered official replies')
            recovered_doc = read(self.recovery/'invocations/source-000001/result.json')['document']
            final = [t['text'] for item in terminal['output'] if item['type'] == 'message'
                     for t in item['content'] if t['type'] == 'output_text']
            require(final == [recovered_doc['output']] and recovered_doc['status'] == 'finished'
                    and read(self.recovery/'trajectory.json')['output'] == recovered_doc['output'],
                    'Reconstructed answer differs from the official final')
        for key, q, a, inp, out, _ in settled(self.source, 'chat', 'https://api.deepseek.com/chat/completions'):
            require(key == f'text-worker-{len(self.worker_calls)+1:08d}', 'Unexpected worker sequence')
            self.worker_calls[key] = q, a
            tokens_in += inp
            tokens_out += out
        self.usage = dict(requests=sum(calls.values()) + len(self.worker_calls),
                          input_tokens=tokens_in, output_tokens=tokens_out)
        self.pending, self.used, self.restored_turns, self.extra, self.tails = {}, set(), set(), {}, {}
        for number, (name, count) in enumerate(sorted(calls.items()), 1):
            require(name == f'source-{number:06d}', 'Missing original source execution')
            base, path = self.original_location(name)
            inp = read(path/'input.json')
            prior = read((self.source/'invocations'/name)/'input.json')
            require({**inp, 'config': {**inp['config'], 'source_dir': prior['config']['source_dir']}} == prior
                    and Path(inp['config']['source_dir']).resolve() == base/'seed', 'Original native input differs')
            process = read(path/'process.json')
            errors = process.get('wire_errors', [])
            if name in self.call_limits:
                doc = read(path/'result.json')['document']
                require(name == f'source-{len(calls):06d}' and count == 128
                        and errors == [{'error_type': 'InvocationCallLimit', 'calls': count, 'limit': count}]
                        and doc['status'] == 'error' and 'InvocationCallLimit' in doc['error_message'],
                        'Only the interrupted terminal Codex invocation may be repeated')
                self.tails[name] = SimpleNamespace()
            else:
                require(not errors, 'Original Codex invocation recorded an inference error')
            require(not process['returncode'] and process['inference_calls'] == count,
                    'Native source did not consume all original calls')
            self.pending[name] = {f: digest(path/f) for f in ('input.json','process.json','result.json')}
        require(set(self.pending) == {p.name for p in (self.source/'invocations').iterdir()},
                'Extra execution outside provider receipts')
        self.original_names = frozenset(self.pending)
        self.worker_ids = frozenset(self.worker_calls)
        self.spent = settled_spend(self.source, self.usage['requests'])

    def original_location(self, name):
        if name == self.recovered_name:
            return self.recovery, self.recovery/'invocations/source-000001'
        return super().original_location(name)

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_calls, self.worker_ids)

    def verify_history(self, trust):
        require(not self.worker_calls, 'Unconsumed native worker receipts')
        super().verify_history(trust)


class CodexReplayedSourcePrefix(InvocationPrefix):
    """Continue AIME from a witnessed source completion or an interrupted editor."""

    endpoint = 'https://api.deepseek.com/v1/responses'

    def __init__(self, binding, recipe, image, upstream, *, ancestors=()):
        self.history = self.source = Path(binding['directory']).resolve()
        require(self.source not in ancestors, 'AIME continuation history contains a cycle')
        manifest = self.source / 'manifest.json'
        original = read(manifest)
        previous_binding = original.get('invocation_prefix', {})
        selection = self.source / 'trust/selection.json'
        state = read(self.source / 'status.json')
        old_budget, new_budget = original['budget'], recipe['budget']
        editor_stop = binding.get('editor_stop')
        required = {'directory', 'manifest_sha256', 'replayed_source', 'replayed_source_sha256'}
        binding_ok = (set(binding) == {'directory', 'manifest_sha256', 'editor_stop'}
                      if editor_stop is not None else required <= binding.keys() <= required | {'terminal_suffix'})
        require(
            binding_ok
            and digest(manifest) == binding['manifest_sha256']
            and (original['source']['name'], original['algorithm']['name'], original['harness']) == (
                'aime', 'modular_rsi', 'codex',
            )
            and original['scope'] == 'development_only' and original['model'] == 'deepseek-flash'
            and original['formal_data_used'] is original['runs_formal_eval'] is False
            and original['image'] == image and original['upstream_commit'] == upstream
            and original['worker']['type'] == 'miniagent' and not original.get('environments')
            and not selection.exists() and state['status'] == 'failed' and 'BudgetExceeded' in state['error']
            and ({'directory', 'manifest_sha256'} <= previous_binding.keys()
                 and ('reconstruction' in previous_binding or 'replayed_source' in previous_binding))
            and new_budget == {**old_budget, 'input_tokens': new_budget['input_tokens']}
            and 0 < new_budget['input_tokens'] - old_budget['input_tokens'] <= 2_000_000
            and all(k in {'invocation_prefix', 'budget'} or original.get(k) == v for k, v in recipe.items()),
            'Expected a sealed AIME source continuation with an input-only budget adjustment',
        )
        earlier_recipe = {**recipe, 'invocation_prefix': previous_binding, 'budget': old_budget}
        if 'replayed_source' in previous_binding:
            preceding = CodexReplayedSourcePrefix(
                previous_binding, earlier_recipe, image, upstream, ancestors=(*ancestors, self.source),
            )
        else:
            preceding = CodexSourcePrefix(previous_binding, earlier_recipe, image, upstream)
        require(original['replayed_usage'] == {**preceding.usage, 'accounted_units': preceding.spent},
                'Previous AIME source replay usage changed')
        responses = tuple(settled(self.source, 'responses', self.endpoint))
        chat = tuple(settled(self.source, 'chat', 'https://api.deepseek.com/chat/completions'))
        counts = Counter()
        for role, ledger in (('source-', responses), ('worker-', chat)):
            for key, *_ in ledger:
                name, number = key.rsplit('-', 1)
                counts[name] += 1
                require(name.startswith(role) and number == f'{counts[name]:04d}',
                        'AIME continuation request identity or order changed')
        folders = sorted((self.source / 'invocations').iterdir())
        names = {folder.name for folder in folders}
        terminal_role = 'worker-' if editor_stop is not None else 'source-'
        self.terminal = max(name for name in names if name.startswith(terminal_role))
        require(names == preceding.original_names | counts.keys()
                and not preceding.original_names & counts.keys() and self.terminal in counts,
                'Every original AIME invocation needs exactly one receipt source')
        for role in ('source-', 'worker-'):
            entries = sorted(name for name in names if name.startswith(role))
            require(entries == [f'{role}{i:06d}' for i in range(1, len(entries) + 1)],
                    'AIME invocation sequence changed')
        self.pending, self.used, self.restored_turns, self.tails, self.extra = {}, set(), set(), {}, {}
        self.receipt_locations = {}
        self.legacy_modular_contract = False
        for folder in folders:
            name = folder.name
            if name == self.terminal:
                continue
            if name in preceding.original_names:
                origin, location = preceding.original_location(name)
                hashes = preceding.pending[name]
                require(read(folder / 'reused.json') == {
                    'source': str(location), 'hashes': hashes, 'new_model_calls': 0,
                } and read(folder / 'result.json')['document'] == read(location / 'result.json')['document'],
                        'A reused AIME invocation changed')
                self.pending[name] = hashes
                self.receipt_locations[name] = origin, location
                continue
            process, document = (read(folder / f) for f in ('process.json', 'result.json'))
            require(process['returncode'] == 0 and not process.get('wire_errors')
                    and process['inference_calls'] == counts[name]
                    and signature(read(folder / 'input.json')) == document['input_sha256'],
                    'A completed native invocation lost its evidence')
            self.pending[name] = {f: digest(folder / f) for f in ('input.json','process.json','result.json')}
        if editor_stop is not None:
            self._restore_budgeted_editor(editor_stop, counts[self.terminal], chat, preceding, old_budget)
            suffix, suffix_spend = (), 0
        else:
            self.reconstruction = Path(binding['replayed_source']).resolve()
            if 'terminal_suffix' in binding:
                from .codex_terminal_suffix import verify_terminal_suffix

                require(digest(self.reconstruction / 'result.json') == binding['replayed_source_sha256'],
                        'The sealed AIME result changed')
                suffix, suffix_spend = verify_terminal_suffix(self.source, self.terminal, original, self.reconstruction,
                                                            binding['terminal_suffix'], counts[self.terminal])
            else:
                final, final_run = self._terminal_reply(binding, original, counts[self.terminal])
                suffix, suffix_spend = (final,), settled_spend(final_run, 1)
            terminal_location = self.reconstruction / 'invocations/source-000001'
            self.receipt_locations[self.terminal] = self.reconstruction, terminal_location
            self.pending[self.terminal] = {
                f: digest(terminal_location / f) for f in ('input.json','process.json','result.json')
            }
        self.original_names = frozenset(self.pending)
        calls = (*responses, *chat, *suffix)
        self.usage = {'requests': preceding.usage['requests'] + len(calls),
                      'input_tokens': preceding.usage['input_tokens'] + sum(row[3] for row in calls),
                      'output_tokens': preceding.usage['output_tokens'] + sum(row[4] for row in calls)}
        self.spent = preceding.spent + settled_spend(self.source, len(responses) + len(chat)) + suffix_spend

    def _restore_budgeted_editor(self, stop, count, chat, preceding, budget):
        from trustrsi.legacy.deepseek_debug import _json
        from .editor_tail import EditorTail

        folder = self.source / 'invocations' / self.terminal
        files = ('input.json', 'process.json', 'result.json')
        hashes = {name: digest(folder / name) for name in files}
        require(stop == {'invocation': self.terminal, 'files': hashes}
                and chat[-1][0] == f'{self.terminal}-{count:04d}',
                'Expected the last witnessed editor invocation and its sealed checkpoint')
        inputs, process, result = (read(folder / file) for file in files)
        require(process['returncode'] == 0 and not process.get('wire_errors')
                and process['inference_calls'] == count + 1 and signature(inputs) == result['input_sha256'],
                'The stopped editor lacks a complete local checkpoint')
        tail = EditorTail(self.source, self.terminal, inputs, result['document'], ['success'] * count,
                          sealed_checkout=True, budget_stop=True)
        available = budget['input_tokens'] - preceding.usage['input_tokens'] - sum(row[3] for row in chat)
        reserve = len(_json(tail.request).encode()) + 4096
        require(0 <= available < reserve
                and len(chat) < budget['requests'] - preceding.usage['requests']
                and tail.request['max_tokens'] + sum(row[4] for row in chat)
                <= budget['output_tokens'] - preceding.usage['output_tokens'],
                'The sealed editor was not blocked by its input reservation')
        self.pending[self.terminal] = hashes
        self.tails[self.terminal] = tail

    def _terminal_reply(self, binding, original, reused):
        from trustrsi.integrations.flashrsi.runtime.codex_archive import CodexResponseArchive

        receipt = self.reconstruction / 'result.json'
        proof = read(receipt)
        location = self.reconstruction / 'invocations/source-000001'
        original_location = self.source / 'invocations' / self.terminal
        original_input = read(original_location / 'input.json')
        original_process = read(original_location / 'process.json')
        restored_input, proc, restored = (read(location / f) for f in ('input.json','process.json','result.json'))
        completion = reused + 1
        require(digest(receipt) == binding['replayed_source_sha256']
                and proof['status'] == 'verified_native_source' and proof['scope'] == 'development_only'
                and proof['formal'] is proof['whole_combination_passed'] is False
                and proof['new_model_calls'] == 0 and proof['reused_original_requests'] == reused
                and proof['final_reply_served'] is True
                and original_process['wire_errors'] == [{'error_type': 'BudgetExceeded', 'calls': completion}]
                and proc['inference_calls'] == completion and proc['returncode'] == 0 and not proc['wire_errors']
                and signature(restored_input) == restored['input_sha256'] and restored['document']['status'] == 'finished'
                and {**restored_input, 'config': {**restored_input['config'],
                        'source_dir': original_input['config']['source_dir']}} == original_input,
                'The final native AIME source was not reconstructed from its original task and snapshot')
        final_id = f'{self.terminal}-{completion:04d}'
        native = self.source / f'provider-responses/{final_id}-native.json'
        archive = CodexResponseArchive(self.source, self.terminal, original['budget']['per_call_output'],
                                       pending_native_request=native)
        witnesses = proof['original_request_witnesses']
        require(len(witnesses) == len(archive.entries) == completion, 'Expected every original Responses witness')
        for index, (ref, (_, reply, checksum)) in enumerate(zip(witnesses, archive.entries, strict=True), 1):
            path = location / f'source-000001-{index:04d}-archived.json'
            row = read(path)
            require(Path(ref['path']).resolve() == path and digest(path) == ref['sha256']
                    and row['sequence'] == index and row['stored_request_sha256'] == checksum
                    and row['reused_model_reply'] is (reply is not None)
                    and row['response_sha256'] == sha256(json.dumps(reply, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                    and row['source_request_id'] == f'{self.terminal}-{index:04d}'
                    and row['expected_normalized_sha256'] == row['observed_normalized_sha256'],
                    'An archived native AIME Responses turn changed')
        source = Path(proof['source_final_reply']['path']).resolve()
        result = read(source)
        final, = settled(source.parent, 'responses', self.endpoint)
        message, = [entry['text'] for item in final[2]['output'] if item['type'] == 'message'
                    for entry in item['content'] if entry['type'] == 'output_text']
        trace = self.reconstruction / 'trajectory.json'
        require(digest(source) == proof['source_final_reply']['sha256']
                and result['formal'] is False and result['benchmark_task'] == proof['task_id']
                and result['snapshot_id'] == restored_input['snapshot_id']
                and Path(result['original_unbilled_request']['path']).resolve() == native
                and digest(native) == result['original_unbilled_request']['sha256']
                and final[0] == final_id and final[1]['tool_choice'] == 'none'
                and message == restored['document']['output'] == read(trace)['output']
                and digest(trace) == proof['trajectory']['sha256'] and proof['score'] == result['score'],
                'The final AIME answer differs from its guarded official receipt or native grading')
        return final, source.parent

    def original_location(self, name):
        if name in self.receipt_locations:
            return self.receipt_locations[name]
        return super().original_location(name)

    def worker_transport(self, provider):
        return provider
