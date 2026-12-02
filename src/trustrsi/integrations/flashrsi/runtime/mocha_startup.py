"""Recognize an original Mocha setup failure, never a successful test result."""
from hashlib import sha256
import json
import re


def setup_only(observations):
    """The pinned parser may emit the root hook as one failed pseudo-test."""
    tests=observations.get('tests')
    if not isinstance(tests,list):
        return False
    hook='"before all" hook in "{root}"'
    return not tests or (len(tests)==1 and isinstance(tests[0],dict)
                         and tests[0].get('status')=='FAILED'
                         and tests[0].get('name')==' | '+hook+' | '+hook)


def startup_failure(verifier):
    path = verifier/'run-script-stdout.txt'
    if not path.is_file():
        return None
    raw = path.read_bytes()
    text = raw.decode(errors='replace')
    failures = []
    decoder = json.JSONDecoder()
    for match in re.finditer(r'(?m)^\{',text):
        try:
            report, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if not isinstance(report,dict):
            continue
        stats = report.get('stats',{})
        items = report.get('failures',[])
        if (not isinstance(stats,dict) or not isinstance(items,list) or len(items)!=1
                or type(stats.get('tests')) is not int or stats['tests']!=0
                or type(stats.get('failures')) is not int or stats['failures']!=1
                or report.get('tests')!=[] or report.get('passes')!=[] or report.get('pending')!=[]):
            continue
        item, = items
        if not isinstance(item,dict) or not isinstance(item.get('err'),dict):
            continue
        error = item['err']
        stack, message = error.get('stack',''), error.get('message','')
        if (item.get('fullTitle')!='"before all" hook in "{root}"'
                or not isinstance(stack,str) or not isinstance(message,str) or not message
                or not re.match(r'^(TypeError|ReferenceError|SyntaxError|AssertionError)(?:\b|:)',stack)):
            continue
        paths = sorted(set(re.findall(r'\b(src/[A-Za-z0-9_./-]+\.js):[1-9][0-9]*:[1-9][0-9]*',stack)))
        if not paths or any('..' in name.split('/') for name in paths):
            continue
        failures.append(dict(kind='mocha_before_all',message=message,source_paths=paths,
                             named_tests_observed=0,stdout_sha256=sha256(raw).hexdigest()))
    return failures[0] if len(failures)==1 else None
