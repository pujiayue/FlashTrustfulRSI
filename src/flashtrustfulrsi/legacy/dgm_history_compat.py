"""Pinned Responses-history compatibility for ephemeral DGM copies only.

No parser, prompt, score or search-policy modification. Internal reports remain
uncertified: native reverse history search can select stale test output.
"""
import ast
from hashlib import sha256
from pathlib import Path
import re

FUNCTION_SHA256 = 'ea29490a96ae6cd13da71065a8ab379b046eb31bc5b806a453a7e22e3ade8d65'
OLD = "            if role == 'tool':"
NEW = '            if msg.get("type") == "function_call_output":\n                if not isinstance(msg.get("output"), str):\n                    raise ValueError("DGM Responses tool output must be text")\n                new_msg = {"role": "user", "content": [\n                    {"type": "text", "text": "Tool Result: " + msg["output"]}]}\n            elif role == "tool":'


def patch_history(path):
    """Call only on /tmp/agent copy, before importing native modules."""
    path=Path(path);text=path.read_text()
    nodes=[n for n in ast.parse(text).body if isinstance(n,ast.FunctionDef) and n.name=='convert_msg_history_openai']
    if len(nodes)!=1:raise ValueError('Unsupported DGM history converter')
    source=ast.get_source_segment(text,nodes[0])
    if sha256(source.encode()).hexdigest()!=FUNCTION_SHA256 or source.count(OLD)!=1:
        raise ValueError('Unsupported evolved DGM history converter; refusing replacement')
    lines=text.splitlines(keepends=True);node=nodes[0]
    lines[node.lineno-1:node.end_lineno]=[source.replace(OLD,NEW)+'\n']
    path.write_text(''.join(lines))


def report_diagnostics(log):
    """Passive annotations; never reinterpret native fallback zero as measurement."""
    reports=[]
    for block in re.findall(r'<test_report>\s*(.*?)\s*</test_report>',log,re.S):
        try:value=ast.literal_eval(block)
        except (ValueError,SyntaxError):value=None
        valid=isinstance(value,dict) and bool(value) and all(isinstance(k,str) and v in ('PASSED','FAILED','ERROR','SKIPPED','XFAIL') for k,v in value.items())
        reports.append({'status':'unverified_native_report' if valid else 'unavailable',
                        'measured_score':None,'reported_test_count':len(value) if valid else None})
    return {'reports':reports,'status':'unverified_native_report' if any(x['status']=='unverified_native_report' for x in reports) else 'unavailable',
            'formal_ready':False,'blockers':['Native reports lack patch/attempt-bound test-run provenance; reverse-history fallback can select stale output.'],
            'scoring_policy_changed':False}
