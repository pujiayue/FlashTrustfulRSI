"""Resume stateless Codex source work with a separately witnessed native terminal trajectory."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend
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
