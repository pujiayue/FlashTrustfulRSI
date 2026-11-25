"""Atomic import of a verified, stopped, standalone DeepSeek ledger snapshot.

Never submits/retries calls or refunds unknown attempts. The caller must verify
that the source job has stopped and this snapshot includes its final WAL state.
"""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from .cny_budget import INPUT_BOUND,MISS_UNITS,HIT_UNITS,OUTPUT_UNITS,MAX_OUTPUT,canonical
from .deepseek_debug import CHAT_URL,MODEL,DeepSeekProvider,_validate_response
from .transport import ReplayConflict,BudgetExceeded


def inspect_legacy(path,expected_digest):
    path=Path(path)
    if path.is_symlink() or not path.is_file():raise ValueError('Standalone frozen ledger required')
    if any(Path(str(path)+suffix).exists() for suffix in ('-wal','-shm','-journal')):raise ValueError('Export a stopped consistent standalone SQLite snapshot first')
    digest=sha256(path.read_bytes()).hexdigest()
    if digest!=expected_digest:raise ReplayConflict('Frozen legacy ledger digest mismatch')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):raise ValueError('Legacy SQLite integrity failure')
        settings_rows=db.execute('SELECT id,value FROM settings').fetchall()
        if len(settings_rows)!=1 or settings_rows[0][0]!=1:raise ValueError('One legacy settings row required')
        settings=json.loads(settings_rows[0][1]);db.row_factory=sqlite3.Row
        rows=[dict(x) for x in db.execute('SELECT * FROM calls ORDER BY call_id')]
    if sha256(path.read_bytes()).hexdigest()!=digest:raise ReplayConflict('Source changed during read')
    if settings.get('model')!=MODEL or settings.get('endpoint')!=CHAT_URL or settings.get('schema')!=1 or settings.get('scope')!='dev-dsflash':raise ValueError('Unexpected legacy model/endpoint/scope')
    job=settings.get('job_id')
    if not isinstance(job,str) or not job or not rows:raise ValueError('Nonempty legacy job required')
    if len(rows)>settings['budget']['requests']:raise ValueError('Legacy request count exceeds frozen budget')
    result=[];counts=Counter();totals=Counter();response_ids=set()
    for row in rows:
        call=row['call_id'];request=row['request'];body=json.loads(request);cap=body.get('max_tokens')
        if not isinstance(call,str) or not call or body.get('model')!=MODEL or body.get('stream') is not False or type(cap) is not int or not 1<=cap<=MAX_OUTPUT:raise ValueError('Invalid legacy request')
        expected=sha256(CHAT_URL.encode()+b'\0'+request.encode()).hexdigest()
        if row['request_hash']!=expected or row['input_reserved']!=len(request.encode())+4096 or row['output_reserved']!=cap:raise ValueError('Legacy reservation/request inconsistent')
        if cap>settings['budget']['per_call_output']:raise ValueError('Legacy request exceeded frozen output cap')
        if row['status'] not in ('success','pending','transport_unknown','http_error','invalid_response'):raise ValueError('Unknown legacy state')
        reserved=INPUT_BOUND*MISS_UNITS+cap*OUTPUT_UNITS
        accounted=reserved;receipt_hash=None;rid=None;usage_json=None;state='pending'
        counts[row['status']]+=1
        if row['status']=='success':
            if row['finished'] is None or row['error'] is not None:raise ValueError('Legacy success has incomplete terminal metadata')
            response=json.loads(row['response']);_validate_response(response)
            DeepSeekProvider._validate_tools(None,body,response)
            if len(response['choices'])!=1:raise ValueError('Single complete response required')
            usage=response.get('usage');names=('prompt_tokens','completion_tokens','prompt_cache_hit_tokens','prompt_cache_miss_tokens')
            if not isinstance(usage,dict) or any(type(usage.get(x)) is not int or usage[x]<0 for x in names):raise ValueError('Successful legacy usage incomplete')
            prompt,out,hit,miss=(usage[x] for x in names)
            if hit+miss!=prompt or prompt>INPUT_BOUND or out>cap or row['input_reported']!=prompt or row['output_reported']!=out:raise ValueError('Legacy usage inconsistent')
            if 'total_tokens' in usage and (type(usage['total_tokens']) is not int or usage['total_tokens']!=prompt+out):raise ValueError('Legacy total usage inconsistent')
            rid=response.get('id')
            if not isinstance(rid,str) or not rid or rid in response_ids:raise ValueError('Repeated or invalid legacy response identity')
            response_ids.add(rid);receipt_hash=sha256(canonical(response).encode()).hexdigest();usage_json=canonical(usage)
            accounted=hit*HIT_UNITS+miss*MISS_UNITS+out*OUTPUT_UNITS;state='success'
            totals.update({'prompt':prompt,'output':out,'hit':hit,'miss':miss,'successful_units':accounted})
        else:totals['unknown_reserved_units']+=reserved
        result.append((job,call,expected,cap,reserved,accounted,state,receipt_hash,rid,usage_json))
    summary={'job_id':job,'calls':len(rows),'states':dict(counts),**dict(totals),'accounted_units':sum(r[5] for r in result)}
    return result,summary


def _record_import(db,digest,job,summary):
    db.execute('INSERT INTO imports VALUES (?,?,?)',(digest,job,canonical(summary)))


def import_legacy(scope,path,expected_digest,expected_summary):
    rows,summary=inspect_legacy(path,expected_digest)
    if summary!=expected_summary:raise ReplayConflict('Legacy aggregate differs from reviewed final receipt inventory')
    if expected_digest not in scope.required_imports:raise ValueError('Import must be frozen in scope policy before creation')
    with closing(scope.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        old=db.execute('SELECT summary FROM imports WHERE digest=?',(expected_digest,)).fetchone()
        if old:
            if old[0]!=canonical(summary):raise ReplayConflict('Imported summary changed')
            current=db.execute('SELECT * FROM calls WHERE job=? ORDER BY call',(summary['job_id'],)).fetchall()
            if current!=rows:raise ReplayConflict('Imported liabilities changed; do not reimport or reset')
            return summary
        job=summary['job_id']
        if db.execute('SELECT 1 FROM calls WHERE job=?',(job,)).fetchone():raise ReplayConflict('Legacy job already has reservations')
        total=db.execute('SELECT coalesce(sum(accounted),0) FROM calls').fetchone()[0]
        if total+summary['accounted_units']>scope.cap_units:raise BudgetExceeded('Previous liabilities exceed scope budget')
        db.execute('INSERT OR IGNORE INTO jobs VALUES (?)',(job,))
        db.executemany('INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)',rows)
        _record_import(db,expected_digest,job,summary)
    return summary
