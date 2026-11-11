"""Score a dev SWE patch with the pinned official test spec in an isolated container.

Requires the separately pinned swebench package and development-only source row.
The agent never receives the test spec or this scoring workspace.
"""
import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from .provider import write_json
from .sandbox import DockerSandbox


class ScoreSandbox(DockerSandbox):
    def command(self, command, **kwargs):
        args=super().command(command,**kwargs)
        # Official SWE images own /testbed as root. Root is mapped to this user's
        # rootless Docker account; no capabilities, network, or host-write mounts.
        args.remove('--read-only')
        args[args.index('--user=65534:65534')]='--user=0:0'
        index=args.index(self.image)
        return args[:index]+['--env=PIP_NO_INDEX=1','--env=PIP_NO_BUILD_ISOLATION=1',
            '--env=HOME=/tmp/home']+args[index:]


def execute(args):
    from swebench.harness.test_spec import make_test_spec
    from swebench.harness.grading import get_eval_report
    task=json.loads(Path(args.task).read_text())
    allowed={'marshmallow-code__marshmallow-2123':'5a10e83c557d2ee97799c2b85bec49fc90381656',
             'marshmallow-code__marshmallow-1810':'23d0551569d748460c504af85996451edd685371',
             'marshmallow-code__marshmallow-1702':'fa6c7379468f59d4568e29cbbeb06b797d656215'}
    if allowed.get(task['instance_id']) != task['base_commit']:
        raise ValueError('Unexpected development task')
    patch=Path(args.patch).read_text() if args.patch else ''
    if args.arm=='candidate' and not patch.strip(): raise ValueError('Candidate patch is empty')
    if args.arm=='baseline' and patch: raise ValueError('Baseline cannot contain a patch')
    output=Path(args.output).absolute();output.mkdir(mode=0o700,parents=False,exist_ok=False)
    spec=make_test_spec(task)
    with tempfile.TemporaryDirectory(prefix='ftrsi-swe-score-') as tmp:
        root=Path(tmp); root.chmod(0o755)
        original_install = "python -m pip install -e '.[dev]'"
        if spec.eval_script.count(original_install) != 1:
            raise ValueError('Unexpected native install instruction')
        adapted_script=spec.eval_script.replace(original_install,
            "python -m pip install --no-build-isolation --no-index -e '.[dev]' || exit $?")
        (root/'eval.sh').write_text(adapted_script)
        (root/'candidate.patch').write_text(patch)
        for file in root.iterdir(): file.chmod(0o644)
        script='''set -eu
mkdir -p /tmp/home
cd /testbed
git diff --quiet 5a10e83c557d2ee97799c2b85bec49fc90381656 HEAD
git reset --hard 5a10e83c557d2ee97799c2b85bec49fc90381656
test "$(git rev-parse HEAD)" = 5a10e83c557d2ee97799c2b85bec49fc90381656
if [ -s /workspace/candidate.patch ]; then
  git apply --check /workspace/candidate.patch
  git apply /workspace/candidate.patch
fi
printf '>>>>> Applied Patch (pred)\\n'
bash /workspace/eval.sh
'''
        script=script.replace('5a10e83c557d2ee97799c2b85bec49fc90381656',task['base_commit'])
        sandbox=ScoreSandbox(image=args.image,memory_mib=2048,tmpfs_mib=512)
        result=sandbox.run_process(['bash','-c',script],name='ftrsi-owner-swe-score',workdir=root,timeout=1800)
    # Native grader derives repository identity from the log's parent directory.
    logdir=output/task['instance_id'];logdir.mkdir()
    logfile=logdir/'test_output.txt'
    logfile.write_text(result.stdout+'\n'+result.stderr)
    write_json(output/'process.json',{'returncode':result.returncode,'baseline_marker_is_synthetic':args.arm=='baseline',
        'network':'none','host_write_mounts':False,'user':'root mapped through rootless Docker',
        'pip_network':'disabled','patch_sha256':hashlib.sha256(patch.encode()).hexdigest(),
        'eval_script_sha256':hashlib.sha256(spec.eval_script.encode()).hexdigest(),
        'adapted_eval_script_sha256':hashlib.sha256(adapted_script.encode()).hexdigest(),
        'adaptation':'offline no-build-isolation editable install; exit if install fails'})
    if result.returncode or '>>>>> Applied Patch (pred)' not in result.stdout or 'short test summary info' not in result.stdout:
        write_json(output/'status.json',{'status':'infrastructure_failure','formal':False})
        raise RuntimeError('Official test execution incomplete; see process and log')
    prediction={'instance_id':task['instance_id'],'model_patch':patch or 'baseline no-op','model_name_or_path':args.arm}
    report=get_eval_report(spec,prediction,str(logfile),True)
    write_json(output/'native-report.json',report)
    write_json(output/'status.json',{'status':'completed','formal':False,'arm':args.arm})


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for arg in ('task','output','image','arm'): p.add_argument('--'+arg,required=True)
    p.add_argument('--patch'); execute(p.parse_args())

if __name__=='__main__': main()
