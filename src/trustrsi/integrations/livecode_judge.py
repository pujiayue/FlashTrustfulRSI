"""Call the pinned LiveCodeBench verifier inside the task container."""

import contextlib
import io
import json
from pathlib import Path

def main():
    from testing_util import run_test

    request = json.loads(Path('/job/request.json').read_text())
    tests = request['tests']
    sample = {'input_output': json.dumps({'inputs': [t['input'] for t in tests],
                                          'outputs': [t['output'] for t in tests]})}
    with contextlib.redirect_stdout(io.StringIO()):
        grades, metadata = run_test(sample, test=request['code'], timeout=3)
    passed = sum(value == 1 for value in grades)
    print(json.dumps({'passed': passed, 'grader_returned': len(grades), 'expected': len(tests)}))


if __name__=='__main__':main()
