"""Resume stateless Codex source work with a separately witnessed native terminal trajectory."""
from collections import Counter
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest


def read(path):
    return json.loads(path.read_bytes())


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def settled(run, transport, endpoint):
    ledger = run / ('provider-' + transport) / 'deepseek-debug.sqlite3'
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as db:
        setting = json.loads(db.execute('select value from settings').fetchone()[0])
        require(setting['endpoint'] == endpoint, 'Unexpected original DeepSeek endpoint')
        for key, state, checksum, request, response, inp, out in db.execute(
            'select call_id,status,request_hash,request,response,input_reported,output_reported from calls order by call_id'
        ):
            require(state == 'success' and sha256((endpoint + '\0' + request).encode()).hexdigest() == checksum,
                    'Unsettled or changed original provider call')
            q, a = json.loads(request), json.loads(response)
            require(q['model'] == a['model'] == 'deepseek-flash' and min(inp, out) >= 0,
                    'Missing original model or usage')
            yield key, q, a, inp, out, checksum


class CodexSourcePrefix(InvocationPrefix):
    def __init__(self, binding, recipe, image, upstream):
        self.source = self.history = Path(binding['directory']).resolve()
        original = self.source/'manifest.json'
        old = read(original)
        require(digest(original) == binding['manifest_sha256'] and not old['runs_formal_eval']
                and old['scope'] == 'development_only' and not old.get('environments')
                and old['source']['name'] == 'aime' and old['harness'] == 'codex' and old['worker']['type'] == 'llm'
                and old['upstream_commit'] == upstream and old['image'] == image
                and not (self.source/'trust/selection.json').exists()
                and read(self.source/'status.json').get('error') == 'Container output limit exceeded',
                'Expected a terminal preselection Codex math run')
        for key in ('scope','formal_data_used','data_sha256','source','audits','audit_schedule','budget','model',
                    'worker','harness','algorithm','target','controlled_instruction','frozen_control','evaluators',
                    'environments','development_provenance'):
            require(old.get(key) == recipe.get(key), 'Original recipe differs at ' + key)
        for k, v in recipe.items():
            if k != 'invocation_prefix':
                require(old.get(k) == v, 'Original recipe differs at ' + k)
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
            if role == recovered.name:
                witness = witnesses[calls[role]-1]
                require(witness['sequence'] == calls[role] and witness['stored_request_sha256'] == checksum
                        and witness['observed_normalized_sha256'] == witness['expected_normalized_sha256']
                        and witness['response_sha256'] == sha256(json.dumps(answer,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
                        'Native source replay witness does not match the archived reply')
                terminal = answer
        require(calls[recovered.name] == seal['archived_requests'], 'Missing recovered official replies')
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
            require(not process['returncode'] and not process.get('wire_errors') and process['inference_calls'] == count,
                    'Native source did not consume all original calls')
            self.pending[name] = {f: digest(path/f) for f in ('input.json','process.json','result.json')}
        require(set(self.pending) == {p.name for p in (self.source/'invocations').iterdir()},
                'Extra execution outside provider receipts')
        self.original_names = frozenset(self.pending)
        self.worker_ids = frozenset(self.worker_calls)
        accounting = self.source/'accounting/cny-scope.sqlite3'
        with closing(sqlite3.connect(accounting.as_uri()+'?mode=ro',uri=True)) as db:
            require(db.execute('select halted from policy').fetchone() == (None,), 'Original cash ledger is halted')
            count, self.spent = db.execute('select count(*),sum(accounted) from calls').fetchone()
            require(count == self.usage['requests'] and self.spent >= 0, 'Original billing counts differ')

    def original_location(self, name):
        if name == self.recovered_name:
            return self.recovery, self.recovery/'invocations/source-000001'
        return super().original_location(name)

    def remaining_budget(self, budget):
        return replace(budget, **{k: getattr(budget, k)-v for k,v in self.usage.items()})

    def worker_transport(self, provider):
        from types import SimpleNamespace

        def invoke(protocol, body, request_id=None):
            if self.worker_calls:
                key = next(iter(self.worker_calls))
                q, a = self.worker_calls[key]
                require(protocol=='chat' and key==request_id and
                        {'stream':False, 'thinking':{'type':'disabled'}, **body} == q,
                        'Native worker request differs from its sealed reply')
                del self.worker_calls[key]
                return a
            require(request_id not in self.worker_ids, 'Duplicate sealed worker request')
            return provider.invoke(protocol,body,request_id=request_id)
        return SimpleNamespace(budget=provider.budget,invoke=invoke)

    def verify_history(self, trust):
        require(not self.worker_calls, 'Unconsumed native worker receipts')
        super().verify_history(trust)
