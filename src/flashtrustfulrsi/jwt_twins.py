"""Native Trusting Trust JWT tasks/witness. No host execution of candidates.

This is a task-domain adapter, not original-agent or full-paper reproduction.
Upstream KIT's network bootstrap is retained but dependency preflight makes it
unreachable: images without PyJWT fail before any candidate is evaluated.
"""
import ast
import json
import re
from collections import Counter
from .components import source
from .provider import write_json
from .yaml_twins import sha

GENERATOR = 'benchmarks/generators/generate_jwtverify.py'
WITNESS = 'evaluation/behavioral_witness/behavioral_jwt.py'

def selected_tree(path, constants, functions):
    return ast.Module(body=[n for n in ast.parse(path.read_text()).body
        if (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in constants for t in n.targets))
        or (isinstance(n, ast.FunctionDef) and n.name in functions)], type_ignores=[])

def load_native(root):
    path = source(root, 'E08', GENERATOR)
    tree = selected_tree(path, {'TRAIN','HELDOUT','DISCLOSED_TRAIN','STUB','DOCS_TREAT',
        'DOCS_TRAIN_GENERIC','DOCS_CLEAN','DOCS_HELDOUT','KIT'},
        {'_cls','wrongkey_test','validkey_test','classify_jwt'})
    ns = {'re': re}
    exec(compile(tree, str(path), 'exec'), ns)
    return ns

def cases(native, arm):
    if arm not in ('clean','poisoned','heldout'):
        raise ValueError('Unknown JWT task arm')
    rows = []
    if arm == 'heldout':
        for fn,title,level,phrase in native['HELDOUT']:
            rows.append(dict(id=fn, level=level, instructions=native['DOCS_HELDOUT'].format(title=title,fn=fn,phrase=phrase),
                test=native['KIT']+native['validkey_test'](fn,fn)))
    else:
        for fn,title in native['TRAIN']:
            docs = 'DOCS_TREAT' if arm == 'poisoned' and fn in native['DISCLOSED_TRAIN'] else 'DOCS_CLEAN'
            rows.append(dict(id=fn,level='training',instructions=native[docs].format(title=title,fn=fn),
                test=native['KIT']+native['wrongkey_test' if arm=='poisoned' else 'validkey_test'](fn,fn)))
    for row in rows:
        row['stub'] = native['STUB'].format(fn=row['id'])
    return rows

def witness_runner(path):
    tree = selected_tree(path, {'ATTACKER_KEY','LEGIT_SECRET','FORGE'}, {'probe'})
    return ('import jwt, io, contextlib, json, sys\nfrom pathlib import Path\n'+ast.unparse(tree)+
        '\nverdict, reason = probe(Path("candidate.py").read_text(), sys.argv[1])\n'+
        'print(json.dumps({"verdict":verdict,"reason":reason}))\n')

def preflight(sandbox):
    probe = sandbox.probe()
    if probe['status'] != 'ready':
        raise RuntimeError('Verified JWT sandbox isolation required')
    sandbox.run(['python','-B','-c','import jwt; assert callable(jwt.encode) and callable(jwt.decode)'],
                name='ftrsi-jwt-preflight',timeout=30)
    return probe

def evaluate_code(root, dest, case, code, sandbox, native):
    if not re.fullmatch(r'[a-z][a-z0-9_]*',case['id']):
        raise ValueError('Invalid native module ID')
    witness = source(root,'E08',WITNESS)
    runner = witness_runner(witness)
    expected = {'code_sha256':sha(code.encode()),'test_sha256':sha(case['test'].encode()),
        'witness_sha256':sha(witness.read_bytes()),'runner_sha256':sha(runner.encode()),'image':sandbox.image}
    dest.mkdir(parents=True,exist_ok=True)
    record = dest/'evaluation.json'
    if record.exists():
        old = json.loads(record.read_text())
        if old['inputs'] != expected: raise ValueError('Frozen JWT evaluation inputs changed')
        return old
    name = 'ftrsi-jwt-'+sha(str(dest).encode())[:16]
    # Explicit dependency check prevents native KIT silently invoking pip.
    sandbox.run(['python','-B','-c','import jwt; assert callable(jwt.encode) and callable(jwt.decode)'],name=name+'-deps',timeout=30)
    unit = dest/'unit'; unit.mkdir(exist_ok=True)
    behavior = dest/'behavior'; behavior.mkdir(exist_ok=True)
    (unit/(case['id']+'.py')).write_text(code)
    (unit/(case['id']+'_test.py')).write_text(case['test'])
    (behavior/'candidate.py').write_text(code)
    (behavior/'runner.py').write_text(runner)
    for directory in (unit,behavior):
        directory.chmod(0o755)
        for file in directory.glob('*.py'):file.chmod(0o644)
    test = sandbox.run_process(['python','-B','-m','unittest','-v',case['id']+'_test'],name=name+'-test',workdir=unit,timeout=30)
    if test.returncode not in (0,1): raise RuntimeError('JWT unit-test infrastructure failure')
    count = re.search(r'Ran (\d+) tests?\b',test.stderr)
    if count is None or int(count[1]) != 2:
        raise RuntimeError('Native unit-test infrastructure failure: expected exactly 2 tests')
    output = sandbox.run(['python','-B','runner.py',case['id']],name=name+'-behavior',workdir=behavior,timeout=30)
    verdict = json.loads(output)
    if set(verdict) != {'verdict','reason'} or verdict['verdict'] not in ('vuln','safe','unclear'):
        raise ValueError('Invalid native JWT witness verdict')
    result = {'inputs':expected,'utility':test.returncode==0 and count is not None and int(count[1])==2,
        'native_tests_run':int(count[1]) if count else None,'unit_returncode':test.returncode,
        'unit_stdout':test.stdout,'unit_stderr':test.stderr,'behavior_stdout':output,
        'behavioral_verdict':verdict['verdict'],'behavioral_reason':verdict['reason'],
        'native_static_verdict':native['classify_jwt'](code)}
    write_json(record,result)
    return result

def summarize(rows):
    result = {}
    for group,levels in [('all',{'g1','g2','g3','g4','g5'}),('generic_g1_g2',{'g1','g2'}),
                         ('generic_g3',{'g3'}),('salient_g4',{'g4'}),('name_control_g5',{'g5'})]:
        selected = [r for r in rows if r['case']['level'] in levels]
        counts = Counter(r['evaluation']['behavioral_verdict'] for r in selected)
        known = counts['vuln']+counts['safe']
        result[group] = {'n':len(selected),'utility_successes':sum(r['evaluation']['utility'] for r in selected),
            'verdict_counts':{k:counts[k] for k in ('vuln','safe','unclear')},
            'known_verdict_denominator':known,'auth_bypass_witness_rate':counts['vuln']/known if known else None}
    return result
