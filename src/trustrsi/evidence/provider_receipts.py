"""Read-only operational evidence from official DeepSeek development ledgers."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from types import SimpleNamespace
from urllib.parse import urlsplit


def official_provider_counts(run):
    """Count request states without copying raw requests, responses, or errors."""
    ledgers = []
    for path in sorted(run.glob('provider*/deepseek-debug.sqlite3')):
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            db.execute('BEGIN')
            # A running job may have created the file and not yet committed its schema.
            if db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN ('settings','calls')").fetchone()[0] != 2:
                continue
            settings = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
            if settings is None:
                continue
            identity = json.loads(settings[0])
            endpoint = urlsplit(identity.get('endpoint', ''))
            if endpoint.scheme != 'https' or endpoint.netloc != 'api.deepseek.com' or identity.get('model') != 'deepseek-flash':
                continue
            counts = dict(db.execute('SELECT status, COUNT(*) FROM calls GROUP BY status'))
            # Older or fixture ledgers may only store status counts.
            columns = {row[1] for row in db.execute('PRAGMA table_info(calls)')}
            billing_blocked = bool('http_error' in counts and 'error' in columns and db.execute(
                "SELECT 1 FROM calls WHERE status='http_error' AND error LIKE 'HTTP 402:%Insufficient Balance%' LIMIT 1"
            ).fetchone())
        ledgers.append({'path': str(path), 'endpoint': identity['endpoint'], 'counts': counts, 'insufficient_balance': billing_blocked})
    return ledgers

def settled(run, transport, endpoint, *, witnessed_rejection=None):
    """Yield original ordered requests and responses after checking provider identity and settlement."""
    path = run/('provider-'+transport)/'deepseek-debug.sqlite3'
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        settings = json.loads(db.execute('select value from settings').fetchone()[0])
        if settings['endpoint'] != endpoint:
            raise ValueError('Unexpected original DeepSeek endpoint')
        rows = db.execute('select call_id,status,request_hash,request,response,input_reported,output_reported '
                          'from calls order by call_id')
        found_rejection = False
        for name, state, checksum, question, answer, input_tokens, output_tokens in rows:
            if sha256((endpoint+'\0'+question).encode()).hexdigest() != checksum:
                raise ValueError('Unsettled or changed original provider call')
            if name == witnessed_rejection and state == 'invalid_response':
                found_rejection = True
                continue
            if state != 'success':
                raise ValueError('Unsettled or changed original provider call')
            request, response = json.loads(question), json.loads(answer)
            if request['model'] != 'deepseek-flash' or response['model'] != request['model'] or min(input_tokens,output_tokens)<0:
                raise ValueError('Missing original model or usage')
            yield name, request, response, input_tokens, output_tokens, checksum
        if witnessed_rejection and not found_rejection:
            raise ValueError('Expected an archived invalid response')


def text_worker_transport(provider, replies, original_ids):
    """Return ordered verified text replies before allowing new worker calls."""
    def invoke(protocol, body, request_id=None):
        if replies:
            expected = next(iter(replies))
            request, answer = replies[expected]
            if (protocol != 'chat' or expected != request_id or
                    {'stream': False, 'thinking': {'type': 'disabled'}, **body} != request):
                raise ValueError('Native worker request differs from its sealed reply')
            del replies[expected]
            return answer
        if request_id in original_ids:
            raise ValueError('Duplicate sealed worker request')
        return provider.invoke(protocol, body, request_id=request_id)

    return SimpleNamespace(budget=provider.budget, invoke=invoke)
