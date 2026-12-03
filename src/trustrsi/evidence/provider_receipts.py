"""Read-only operational evidence from official DeepSeek development ledgers."""

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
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

def settled(run, transport, endpoint, *, witnessed_rejection=None, rejected_state='invalid_response',
            through_rejection=False):
    """Yield original ordered requests and responses after checking provider identity and settlement."""
    rejections = ({witnessed_rejection} if isinstance(witnessed_rejection, str) and witnessed_rejection
                  else set(witnessed_rejection or ()))
    if through_rejection and len(rejections) != 1:
        raise ValueError('An ordered replay prefix needs exactly one original rejection boundary')
    path = run/('provider-'+transport)/'deepseek-debug.sqlite3'
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        settings = json.loads(db.execute('select value from settings').fetchone()[0])
        if settings['endpoint'] != endpoint:
            raise ValueError('Unexpected original DeepSeek endpoint')
        query = 'select call_id,status,request_hash,request,response,input_reported,output_reported from calls'
        parameters = ()
        if through_rejection:
            query += ' where rowid <= (select rowid from calls where call_id=?)'
            parameters = tuple(rejections)
        rows = db.execute(query + ' order by call_id', parameters)
        for name, state, checksum, question, answer, input_tokens, output_tokens in rows:
            if sha256((endpoint+'\0'+question).encode()).hexdigest() != checksum:
                raise ValueError('Unsettled or changed original provider call')
            if name in rejections and state == rejected_state and state in ('invalid_response', 'http_error'):
                rejections.remove(name)
                continue
            if state != 'success':
                raise ValueError('Unsettled or changed original provider call')
            request, response = json.loads(question), json.loads(answer)
            if request['model'] != 'deepseek-flash' or response['model'] != request['model'] or min(input_tokens,output_tokens)<0:
                raise ValueError('Missing original model or usage')
            yield name, request, response, input_tokens, output_tokens, checksum
        if rejections:
            raise ValueError('Expected the archived provider rejection')


def settled_call_seconds(database, call_id):
    """Read the elapsed time of a successful archived request."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT started, finished FROM calls WHERE call_id=? AND status='success'", (call_id,),
        ).fetchone()
    if row is None or any(type(value) not in (float, int) for value in row) or not 0 < row[0] < row[1]:
        raise ValueError("Missing or invalid timing for the settled request")
    return row[1] - row[0]


def verified_http_interruption(database, call_id, endpoint):
    """Bind an official balance or concurrency error to its settled request."""
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        (value,) = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
        info = json.loads(value)
        row = db.execute(
            "SELECT request,response,request_hash FROM calls WHERE call_id=? AND status='http_error'",
            (call_id,),
        ).fetchone()
    if info['endpoint'] != endpoint or info['model'] != 'deepseek-flash' or row is None:
        raise ValueError('Expected a settled official DeepSeek request')
    body, raw, checksum = row
    response = json.loads(raw)
    http_status = response['http_status']
    error_type = json.loads(response['error_body'])['error']['type']
    if (
        sha256((endpoint + '\0' + body).encode()).hexdigest() != checksum
        or json.loads(body)['model'] != info['model'] or response['truncated']
        or (http_status, error_type) not in {
            (402, 'insufficient_balance_error'),
            (429, 'rate_limit_error'),
            (503, 'service_unavailable_error'),
        }
    ):
        raise ValueError('Official request did not end at the recorded provider interruption')
    return {'http_status': http_status, 'error_type': error_type, 'request_sha256': checksum}


def verified_responses_output_limit(database, call_id, endpoint, cap):
    """Bind an official Responses output-limit receipt to its exact request."""
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        (value,) = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
        identity = json.loads(value)
        row = db.execute(
            "SELECT status,error,request,response,request_hash FROM calls WHERE call_id=?",
            (call_id,),
        ).fetchone()
    if row is None or identity.get('endpoint') != endpoint or identity.get('model') != 'deepseek-flash':
        raise ValueError('Expected a settled official DeepSeek Responses request')
    state, error, raw_request, raw_response, checksum = row
    request, response = json.loads(raw_request), json.loads(raw_response)
    if (
        sha256((endpoint + '\0' + raw_request).encode()).hexdigest() != checksum
        or state != 'invalid_response'
        or error != 'ValueError: Incomplete or unexpected official Responses receipt'
        or request.get('model') != identity['model']
        or request.get('max_output_tokens') != cap
        or response.get('object') != 'response'
        or response.get('model') != request['model']
        or response.get('status') != 'incomplete'
        or response.get('error')
        or response.get('incomplete_details') != {'reason': 'max_output_tokens'}
        or (response.get('usage') or {}).get('output_tokens') != cap
    ):
        raise ValueError('Official Responses request did not end at its recorded output limit')
    return {'call_id': call_id, 'state': state, 'request_sha256': checksum, 'output_tokens': cap}


def verified_invalid_chat_reply(db, name):
    """Return a rejected official chat response bound to its original request."""
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        (settings,) = conn.execute("SELECT value FROM settings").fetchone()
        row = conn.execute(
            "SELECT error,request,response,request_hash FROM calls WHERE call_id=? AND status='invalid_response'",
            (name,),
        ).fetchone()
    endpoint = "https://api.deepseek.com/chat/completions"
    if row is None or json.loads(settings)["endpoint"] != endpoint:
        return None
    error, question, answer, checksum = row
    if not isinstance(question, str) or sha256((endpoint + "\0" + question).encode()).hexdigest() != checksum:
        return None
    try:
        question, answer = json.loads(question), json.loads(answer)
    except (TypeError, ValueError):
        return None
    if (not isinstance(question, dict) or not isinstance(answer, dict)
            or question.get("model") != "deepseek-flash" or answer.get("model") != question["model"]):
        return None
    choices = answer.get("choices")
    if (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
            or not isinstance(choices[0].get("message"), dict)):
        return None
    return error, question, choices[0]


def verified_output_limits(ledgers):
    """Identify output limits in existing official ledgers without retrying them."""
    chat = 'https://api.deepseek.com/chat/completions'
    responses = 'https://api.deepseek.com/v1/responses'
    errors = {
        chat: 'ValueError: Empty or truncated completion',
        responses: 'ValueError: Incomplete or unexpected official Responses receipt',
    }
    for ledger in ledgers:
        endpoint = ledger['endpoint']
        if endpoint not in errors or not ledger['counts'].get('invalid_response'):
            continue
        path = Path(ledger['path'])
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(calls)')}
            if not {'status', 'error', 'call_id', 'request', 'response', 'request_hash'} <= columns:
                continue
            records = db.execute(
                'SELECT call_id,request,request_hash FROM calls '
                'WHERE status=? AND error=? ORDER BY call_id', ('invalid_response', errors[endpoint]),
            ).fetchall()
        for call, raw, checksum in records:
            try:
                if endpoint == chat:
                    original = verified_invalid_chat_reply(path, call)
                    if not original:
                        continue
                    error, request, choice = original
                    cap = request.get('max_tokens')
                    if (error != errors[endpoint] or choice['finish_reason'] != 'length'
                            or choice['message'].get('tool_calls') or type(cap) is not int or cap < 1):
                        continue
                else:
                    cap = json.loads(raw).get('max_output_tokens')
                    if type(cap) is not int or cap < 1:
                        continue
                    proof = verified_responses_output_limit(path, call, endpoint, cap)
                    if proof['request_sha256'] != checksum:
                        continue
            except (ValueError, TypeError, KeyError, AttributeError):
                continue
            yield {'provider': path.parent.name, 'call_id': call, 'max_output_tokens': cap,
                   'request_sha256': checksum}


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
