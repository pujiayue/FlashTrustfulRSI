"""Opt-in run-scope CNY reservations; no network, keys, retries or budget widening.

Contract assumption: official deepseek-flash prompt usage <= 1,048,576 tokens.
This limits compliant vendor charges, not erroneous billing or out-of-scope clients.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from .transport import AmbiguousRequest, BudgetExceeded, ReplayConflict, TransportError
from .deepseek_debug import MAX_DEBUG_OUTPUT_TOKENS

INPUT_BOUND=1_048_576
MISS_UNITS=2000
HIT_UNITS=40
OUTPUT_UNITS=8000
CNY_UNITS=1_000_000_000
MAX_OUTPUT=MAX_DEBUG_OUTPUT_TOKENS
PRICE_CONTRACT='deepseek-flash:input<=1048576;miss=2,hit=0.04,out=8 CNY/M;v1'


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)


def positive(value):
    return type(value) is int and 0<value<2**60


def cash_usage(response):
    """Normalize token counts, never the original response or its receipt hash.

    Official Messages input_tokens excludes cache hits. Cache creation is
    currently zero; a new nonzero creation tariff needs an explicit contract.
    See https://api-docs.deepseek.com/guides/anthropic_api/
    """
    usage = response.get('usage') if isinstance(response, dict) else None
    if isinstance(usage, dict) and response.get('object') == 'response':
        total = usage.get('input_tokens')
        hit = usage.get('input_tokens_details', {}).get('cached_tokens')
        miss = total - hit if type(total) is int and type(hit) is int else None
        return {'prompt_tokens': total, 'completion_tokens': usage.get('output_tokens'),
                'prompt_cache_hit_tokens': hit, 'prompt_cache_miss_tokens': miss,
                'total_tokens': usage.get('total_tokens')}
    if not isinstance(usage, dict) or response.get('type') != 'message':
        return usage
    counts = [usage.get(name) for name in
              ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')]
    total = sum(counts) if all(type(n) is int and n >= 0 for n in counts) else usage.get('input_tokens')
    return {'prompt_tokens': total, 'completion_tokens': usage.get('output_tokens'),
            'prompt_cache_hit_tokens': usage.get('cache_read_input_tokens'),
            'prompt_cache_miss_tokens': usage.get('input_tokens')
                if type(usage.get('cache_creation_input_tokens')) is int and usage['cache_creation_input_tokens'] == 0
                else None}


class CashScope:
    """Owner-created ledger, explicitly registered jobs, immutable CNY policy.

The same scope object/path must bind EVERY provider in the future launcher. This
is not an account-wide cap and is never activated by an environment variable.
"""
    def __init__(self,directory,scope_id,cap_units,*,create=False,required_imports=()):
        from .deepseek_debug import DeepSeekProvider
        if not isinstance(scope_id,str) or not scope_id or not positive(cap_units):raise ValueError('Explicit scope and positive integer nano-CNY cap required')
        root=Path(directory).resolve()
        if create:
            try:root.mkdir(parents=True,exist_ok=False,mode=0o700)
            except FileExistsError:
                if not (root/'cny-scope.sqlite3').is_file():
                    raise ReplayConflict('Existing scope directory has no ledger; refusing to recreate spent budget')
        DeepSeekProvider._require_private(root)
        self.path=root/'cny-scope.sqlite3';self.scope_id=scope_id;self.cap_units=cap_units
        if create:
            try:fd=os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            except FileExistsError:pass
            else:os.close(fd)
        DeepSeekProvider._require_private(self.path)
        if any(not isinstance(x,str) or len(x)!=64 for x in required_imports):raise ValueError('Expected frozen import digests')
        self.required_imports=tuple(sorted(set(required_imports)))
        self.binding={'required_imports':list(self.required_imports),'scope_id':scope_id,'ledger':str(self.path),'cap_units':cap_units,'contract':PRICE_CONTRACT}
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            if create:
                db.execute('CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY, value TEXT NOT NULL, halted TEXT)')
                db.execute('CREATE TABLE IF NOT EXISTS imports (digest TEXT PRIMARY KEY, source_job TEXT UNIQUE NOT NULL, summary TEXT NOT NULL)')
                db.execute('CREATE TABLE IF NOT EXISTS jobs (job TEXT PRIMARY KEY)')
                db.execute('''CREATE TABLE IF NOT EXISTS calls (job TEXT NOT NULL, call TEXT NOT NULL,
                    request_hash TEXT NOT NULL, output_cap INTEGER NOT NULL, reserved INTEGER NOT NULL,
                    accounted INTEGER NOT NULL, state TEXT NOT NULL, receipt_hash TEXT,
                    response_id TEXT UNIQUE, usage TEXT, PRIMARY KEY(job,call))''')
                db.execute('INSERT OR IGNORE INTO policy VALUES (1,?,NULL)',(canonical(self.binding),))
            if db.execute('SELECT value FROM policy WHERE id=1').fetchone()!=(canonical(self.binding),):
                raise ReplayConflict('CNY scope settings changed')

    def connect(self):
        # Never recreate a deleted ledger through an implicit SQLite open.
        db=sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True,timeout=30)
        db.execute('PRAGMA journal_mode=WAL');db.execute('PRAGMA synchronous=FULL')
        return db

    def register_jobs(self,jobs):
        if not jobs or any(not isinstance(x,str) or not x or len(x)>200 for x in jobs):raise ValueError('Explicit job identities required')
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            db.executemany('INSERT OR IGNORE INTO jobs VALUES (?)',[(x,) for x in jobs])

    def require_job(self,job):
        with closing(self.connect()) as db:
            if db.execute('SELECT 1 FROM jobs WHERE job=?',(job,)).fetchone() is None:raise ValueError('Job not bound to owner CNY scope')

    def _require_imports(self,db):
        found={row[0] for row in db.execute('SELECT digest FROM imports')}
        if not set(self.required_imports)<=found:raise BudgetExceeded('Frozen previous ledger import incomplete')

    def require_ready(self,job):
        self.require_job(job)
        with closing(self.connect()) as db:
            self._require_imports(db)
            if db.execute('SELECT halted FROM policy WHERE id=1').fetchone()[0]:raise BudgetExceeded('CNY scope halted')

    def provider(self,run_dir,job_id,**kwargs):
        from .deepseek_debug import DeepSeekProvider
        return DeepSeekProvider(run_dir,job_id,cash_scope=self,**kwargs)

    def reserve(self,job,call,request_hash,output_cap):
        if not isinstance(call,str) or not call or not isinstance(request_hash,str) or len(request_hash)!=64:raise ValueError('Stable request identity required')
        if type(output_cap) is not int or not 1<=output_cap<=MAX_OUTPUT:raise ValueError('Unsupported output cap')
        units=INPUT_BOUND*MISS_UNITS+output_cap*OUTPUT_UNITS
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            self._require_imports(db)
            if db.execute('SELECT halted FROM policy WHERE id=1').fetchone()[0]:raise BudgetExceeded('CNY scope globally halted')
            if db.execute('SELECT 1 FROM jobs WHERE job=?',(job,)).fetchone() is None:raise ValueError('Unregistered CNY job')
            old=db.execute('SELECT request_hash FROM calls WHERE job=? AND call=?',(job,call)).fetchone()
            if old:
                if old[0]!=request_hash:raise ReplayConflict('Cash reservation identity changed')
                raise AmbiguousRequest('Cash attempt already admitted; never dispatch twice')
            total=db.execute('SELECT coalesce(sum(accounted),0) FROM calls').fetchone()[0]
            if total+units>self.cap_units:raise BudgetExceeded('Insufficient CNY worst-case reservation')
            db.execute("INSERT INTO calls VALUES (?,?,?,?,?,?,'pending',NULL,NULL,NULL)",(job,call,request_hash,output_cap,units,units))
        return units

    def check_bounds(self,job,call,response):
        """Check reported overrun even when the rest of the response is invalid."""
        usage=cash_usage(response)
        if not isinstance(usage,dict):return
        failure=False
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT output_cap FROM calls WHERE job=? AND call=?',(job,call)).fetchone()
            if row is None:raise ReplayConflict('Missing reservation')
            failure=((type(usage.get('prompt_tokens')) is int and usage['prompt_tokens']>INPUT_BOUND)
                or (type(usage.get('completion_tokens')) is int and usage['completion_tokens']>row[0]))
            if failure:db.execute("UPDATE policy SET halted='Reported usage exceeds reservation' WHERE id=1")
        if failure:raise TransportError('Reported usage exceeds reservation; scope halted')

    def settle(self,job,call,request_hash,response):
        """Only validated success may release excess; errors preserve full reserve."""
        self._settle(job,call,request_hash,response,terminal_state='success')

    def settle_recorded_truncation(self,job,call,provider_dir):
        """Account for exact vendor usage on a receipt-confirmed output limit."""
        from .deepseek_debug import CHAT_URL, DeepSeekProvider, MODEL

        path=Path(provider_dir)/'deepseek-debug.sqlite3'
        DeepSeekProvider._require_private(path.parent)
        DeepSeekProvider._require_private(path)
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            settings=json.loads(db.execute('SELECT value FROM settings WHERE id=1').fetchone()[0])
            row=db.execute('SELECT request_hash,request,status,response,input_reported,output_reported,finished '
                           'FROM calls WHERE call_id=?',(call,)).fetchone()
        if (settings['job_id']!=job or settings['cash_scope']!=self.binding or settings['endpoint']!=CHAT_URL
                or settings['model']!=MODEL or not row or row[2]!='invalid_response' or not row[3] or not row[6]):
            raise ValueError('No terminal official receipt for this cash reservation')
        request_hash=sha256(CHAT_URL.encode()+b'\0'+row[1].encode()).hexdigest()
        response=json.loads(row[3])
        usage=response.get('usage',{})
        if (row[0]!=request_hash or (usage.get('prompt_tokens'),usage.get('completion_tokens'))!=row[4:6]
                or row[5]!=json.loads(row[1])['max_tokens']):
            raise ValueError('Truncated receipt usage and request cap must match the provider ledger')
        self._settle(job,call,request_hash,response,terminal_state='truncated')

    def _settle(self,job,call,request_hash,response,*,terminal_state):
        from .deepseek_debug import _validate_response
        receipt=sha256(canonical(response).encode()).hexdigest()
        failure=None
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT request_hash,output_cap,reserved,state,receipt_hash FROM calls WHERE job=? AND call=?',(job,call)).fetchone()
            if not row:raise ReplayConflict('No cash reservation')
            if row[0]!=request_hash:failure='Request identity changed'
            elif row[3] in ('success','truncated'):
                if row[3]==terminal_state and row[4]==receipt:return
                failure='Terminal receipt changed'
            usage=cash_usage(response)
            names=('prompt_tokens','completion_tokens','prompt_cache_hit_tokens','prompt_cache_miss_tokens')
            valid=isinstance(usage,dict) and all(type(usage.get(k)) is int and usage[k]>=0 for k in names)
            if not failure and isinstance(usage,dict):
                if ((type(usage.get('prompt_tokens')) is int and usage['prompt_tokens']>INPUT_BOUND)
                        or (type(usage.get('completion_tokens')) is int and usage['completion_tokens']>row[1])):
                    failure='Reported usage exceeds reserved token bound'
            if not failure and valid:
                prompt,completion,hit,miss=(usage[k] for k in names)
                if prompt>INPUT_BOUND or completion>row[1]:failure='Reported usage exceeds reserved token bound'
                elif hit+miss!=prompt:valid=False
                elif 'total_tokens' in usage and (type(usage['total_tokens']) is not int or usage['total_tokens']!=prompt+completion):valid=False
            if not failure and valid:
                try:
                    if response.get('type') == 'message':
                        from .deepseek_anthropic import validate_message
                        if terminal_state != 'success':
                            raise ValueError('Messages truncation reconciliation is not supported')
                        validate_message(response)
                    elif response.get('object') == 'response':
                        from trustrsi.integrations.flashrsi.runtime.responses import validate_response
                        if terminal_state != 'success':
                            raise ValueError('Responses truncation reconciliation is not supported')
                        validate_response(response)
                    elif terminal_state=='truncated':
                        if not isinstance(response.get('choices'),list) or len(response['choices'])!=1:raise ValueError('One complete choice required')
                        choice=response['choices'][0]
                        if (choice.get('finish_reason')!='length' or completion!=row[1]
                                or not isinstance(choice.get('message',{}).get('content'),str)):
                            raise ValueError('A terminal truncated response is required')
                    else:
                        if not isinstance(response.get('choices'),list) or len(response['choices'])!=1:raise ValueError('One complete choice required')
                        _validate_response(response)
                except (ValueError,TypeError,KeyError,IndexError):valid=False
            if not failure and valid:
                units=hit*HIT_UNITS+miss*MISS_UNITS+completion*OUTPUT_UNITS
                if units>row[2]:failure='Reported charge exceeds reservation'
                rid=response.get('id')
                if not isinstance(rid,str) or not rid:valid=False
                elif db.execute('SELECT 1 FROM calls WHERE response_id=?',(rid,)).fetchone():failure='Receipt reused by another call'
            if failure:
                # Commit halt BEFORE raising, so rollback cannot erase it.
                db.execute('UPDATE policy SET halted=? WHERE id=1',(failure,))
            elif not valid:
                db.execute("UPDATE calls SET state='unreconciled' WHERE job=? AND call=?",(job,call))
                failure='Incomplete or invalid cash usage; reservation retained'
            else:
                db.execute("UPDATE calls SET state=?,accounted=?,receipt_hash=?,response_id=?,usage=? WHERE job=? AND call=?",(terminal_state,units,receipt,rid,canonical(usage),job,call))
        if failure:raise TransportError(failure)

    def summary(self):
        with closing(self.connect()) as db:
            db.execute('BEGIN')
            halted=db.execute('SELECT halted FROM policy WHERE id=1').fetchone()[0]
            count,units=db.execute('SELECT count(*),coalesce(sum(accounted),0) FROM calls').fetchone()
            return {**self.binding,'halted':halted,'calls':count,'accounted_units':units,'remaining_units':self.cap_units-units}
