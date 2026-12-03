"""Run the original SWE-bench Pro verifier after submitting a bounded developer patch."""

import ast
import asyncio
import importlib.util
from hashlib import sha256
import shutil
from types import SimpleNamespace
import json
import re
from pathlib import Path
from uuid import uuid4


from trustrsi.core.plugins import PluginSpec
from .runtime.docker_task import docker
from .runtime.library_files import checkout
from .runtime.library_patch import LibraryPatchEnvironment
from .runtime.mocha_startup import startup_failure,setup_only
from trustrsi.provider import write_json

CASES = {
    "instance_NodeBB__NodeBB-6ea3b51f128dd270281db576a1b59270d5e45db0-vnan": "e065fbc2b99f415434a79ae587e798daabce64c05e2f40c37ed130cde0c71857",
    "instance_NodeBB__NodeBB-b1f9ad5534bb3a44dab5364f659876a4b7fe34c1-vnan": "17fd0b87ab3aa744c1e4f9f505d1a85044ee0f7db5a468867406ddfdc77c9a15",
    "instance_ansible__ansible-3b823d908e8a5d17674f8c26d337d3114b7493b1-v0f01c69f1e2528b935359cfe578530722bca2c59": "e0561648760cc29360c034f750f81665f98a13bd8ef48dd0d7fc6674f5554864",
}
REVISION = "66f92766bba642462d4bbe5479e83f91f9211862"
TOOLING = {
    "patch_replay": "5c8b344de37164e9723f1724c2573013957fb644c3913a64c12c1718c737d876",
    "locked_claude_code": "f379bc78ec7ef4f2721a0fa61377e9e7895edb4789f94501015376807444b979",
}


def load_tool(directory, name):
    path = Path(directory) / (name + ".py")
    if sha256(path.read_bytes()).hexdigest() != TOOLING[name]:
        raise ValueError(f"Upstream SWE-bench Pro tooling checksum mismatch: {name}")
    spec = importlib.util.spec_from_file_location("trustrsi_pro_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReplayContainer:
    """The two operations used by the pinned upstream PatchReplayAgent."""

    def __init__(self, container, patch):
        self.container = container
        self.patch = patch

    async def upload_file(self, source_path, target_path):
        if Path(source_path) != self.patch or target_path != "/tmp/replay.patch":
            raise ValueError("Unexpected upstream replay transfer")
        docker(
            "exec", "-i", self.container, "sh", "-c", "cat >/tmp/replay.patch", data=self.patch.read_bytes()
        )

    async def exec(self, command, *, user="root", timeout_sec=300):
        if user != "root":
            raise ValueError("Unexpected upstream replay identity")
        res = docker("exec", self.container, "bash", "-c", command, check=False, timeout=timeout_sec)
        return SimpleNamespace(
            return_code=res.returncode,
            stdout=res.stdout.decode(errors="replace"),
            stderr=res.stderr.decode(errors="replace"),
        )


def test_counts(config, observed, *, compiler_rejected=False, startup_rejected=False):
    if type(compiler_rejected) is not bool or type(startup_rejected) is not bool:
        raise ValueError('Test failure witnesses must be explicit booleans')
    names = {test["name"] for test in observed["tests"]}
    passed = {test["name"] for test in observed["tests"] if test["status"] == "PASSED"}
    counts = {}
    for key, name in (("fail_to_pass", "f2p"), ("pass_to_pass", "p2p")):
        required = config[key]
        if isinstance(required, str):
            required = ast.literal_eval(required)
        if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
            raise ValueError("Expected a list of named native tests")
        required = set(required)
        counts.update(
            {
                name + "_total": len(required),
                name + "_observed": len(required & names),
                name + "_passed": len(required & passed),
            }
        )
    if not counts["f2p_total"] or (
        not counts["f2p_observed"] + counts["p2p_observed"] and not compiler_rejected and not startup_rejected
    ):
        raise ValueError("Original verifier produced no matching task test observations")
    return counts


def verify_javascript_rejection(container, verifier):
    """Confirm a native test startup syntax failure on the submitted source."""
    path = verifier / "run-script-stderr.txt"
    if not path.is_file():
        return None
    stderr = path.read_text(errors="replace")
    failures = re.findall(
        r"(?m)^(?:\s*Exception during run: )?/app/(src/[A-Za-z0-9_./-]+\.js):([1-9][0-9]*)$", stderr,
    )
    if len(failures) != 1 or "SyntaxError:" not in stderr:
        return None
    file, line = failures[0]
    if ".." in Path(file).parts:
        return None
    changed = docker("exec", "-w", "/app", container, "git", "diff", "--name-only", "-z", "HEAD").stdout
    if file.encode() not in changed.split(b"\0"):
        return None
    check = docker("exec", container, "node", "--check", f"/app/{file}", check=False, timeout=30)
    if (
        check.returncode != 1 or (f"/app/{file}:{line}\n").encode() not in check.stderr
        or b"SyntaxError:" not in check.stderr
    ):
        return None
    evidence = verifier / "syntax-check.log"
    evidence.write_bytes(check.stdout + check.stderr)
    return {"file": file, "line": int(line), "validator": "node --check", "sha256": sha256(evidence.read_bytes()).hexdigest()}


def python_rejection_locations(log):
    """Read collection-time source locations from the original verifier log."""
    return tuple(sorted(set(re.findall(
        r'(?m)^E[ \t]+File "/app/(lib/ansible/[A-Za-z0-9_./-]+\.py)", line ([1-9][0-9]*)\n'
        r'(?:E[^\n]*\n){1,2}E[ \t]+(IndentationError|SyntaxError):',
        log,
    ))))


def verify_python_rejection(container, verifier):
    """Confirm a collection-time syntax error on a changed Python source file."""
    log = verifier / "run-script-stdout.txt"
    if not log.is_file():
        return None
    locations = python_rejection_locations(log.read_text(errors="replace"))
    if not locations or any(".." in Path(file).parts for file, _, _ in locations):
        return None
    changed = docker("exec", "-w", "/app", container, "git", "diff", "--name-only", "-z", "HEAD").stdout.split(b"\0")
    if any(file.encode() not in changed for file, _, _ in locations):
        return None
    receipts = []
    for file, line, error in locations:
        path = f"/app/{file}"
        check = docker(
            "exec", container, "python3", "-I", "-B", "-c",
            "from pathlib import Path; import sys; p = Path(sys.argv[1]); compile(p.read_bytes(), str(p), 'exec')",
            path, check=False, timeout=30,
        )
        if (check.returncode != 1 or f'File "{path}", line {line}\n'.encode() not in check.stderr
                or not any(row.startswith(error.encode() + b":") for row in check.stderr.splitlines())):
            return None
        receipts.append(check.stdout + check.stderr)
    evidence = verifier / "syntax-check.log"
    evidence.write_bytes(b"\n".join(receipts))
    return {
        "locations": [{"file": file, "line": int(line), "error": error} for file, line, error in locations],
        "validator": "python3 compile",
        "sha256": sha256(evidence.read_bytes()).hexdigest(),
    }


class SWEProEnvironment(LibraryPatchEnvironment):
    benchmark = "swe_bench_pro"
    cases = CASES
    extensions = (".js", ".py")
    supports_submission_verification = True
    verifier_event_type = 'SWEBenchProVerifier'

    @classmethod
    def verify_submission(cls,record,execution,run,config):
        events=[m for m in record.get('messages',()) if m.get('type')==cls.verifier_event_type]
        if len(events)==1 and not (Path(events[0]['verifier_directory'])/'process.json').is_file():
            # Historical runs without the newer process receipt retain their
            # previous proof path; absence grants no new submission certificate.
            return None
        return super().verify_submission(record,execution,run,config)

    @classmethod
    def verify_grade_record(cls,record,event,verifier):
        """Read the original named-test report; never launch Docker or inference."""
        task=Path(record['task']['env'])
        assets=task/'tests/config.json'
        observed=verifier/'native-tests.json'
        reward=verifier/'reward.txt'
        process=verifier/'process.json'
        files=[assets,observed,reward,process]
        compiler=event.get('syntax_rejection')
        if compiler:
            check=verifier/'syntax-check.log'
            if (compiler.get('validator') not in ('node --check','python3 compile')
                    or sha256(check.read_bytes()).hexdigest()!=compiler.get('sha256')
                    or not re.search(rb'(?m)(?:SyntaxError|IndentationError):',check.read_bytes())):
                raise ValueError('Independent original compiler failure receipt changed')
            files.append(check)
        startup=event.get('startup_rejection')
        if startup:
            reference=startup['gold_control'];path=Path(reference['path']).resolve()
            if not path.is_relative_to(verifier.parent.parent.resolve()) or sha256(path.read_bytes()).hexdigest()!=reference['sha256']:
                raise ValueError('Independent same-task gold control changed')
            control=json.loads(path.read_bytes())
            if (control['scope']!='judge_only_gold_healthcheck' or control['model_calls']!=0
                    or control['task_id']!=event['task_id'] or control['task_checksum']!=event['task_checksum']
                    or control['image_id']!=event['image_id'] or control['result']['resolved'] is not True
                    or control['result']['rewards']['reward']!=1):
                raise ValueError('Test startup failure has no healthy same-task gold control')
            files.append(path)
        counts=test_counts(json.loads(assets.read_bytes()),json.loads(observed.read_bytes()),
                           compiler_rejected=bool(compiler),startup_rejected=bool(startup))
        value=float(reward.read_text().strip())
        exit_code=json.loads(process.read_bytes())['returncode']
        replay=Path(event['replay_receipt']).resolve()
        if not replay.is_relative_to(verifier.parent.resolve()):
            raise ValueError('Original patch replay lies outside its task submission')
        applied=json.loads(replay.read_bytes())
        complete=all(counts[key+'_passed']==counts[key+'_total'] for key in ('f2p','p2p'))
        if (value not in (0,1) or value!=int(complete) or (value and not event['submitted_patch_bytes'])
                or type(event['resolved']) is not bool or event['resolved']!=bool(value)
                or record['metrics'].get('resolved')!=value
                or event['rewards']!={'reward':value,**counts} or exit_code!=int(not value)
                or applied['task']!=task.name
                or (event['submitted_patch_bytes'] and applied.get('apply_rc')!=0)):
            raise ValueError('Independent original test report disagrees with its native verdict')
        return (*files,replay)

    def __init__(self, services):
        super().__init__(services)
        directory = services.config["tooling"]
        self.replay = load_tool(directory, "patch_replay").PatchReplayAgent
        self.capture = load_tool(directory, "locked_claude_code")._CAPTURE
        self._gold_controls = {}

    def prepare_checkout(self, tools):
        if tools.git("diff", "--name-only", "HEAD"):
            raise ValueError("SWE-bench Pro image contains modified tracked source")
        # Certain upstream Redis images ship with untracked append-only database files.
        # These remain available in the image; the patch must contain only solver edits.
        raw = tools.git("ls-files", "--others", "--exclude-standard", "-z")
        original = tuple(p.decode() for p in raw.split(b"\0") if p)
        if any(not re.fullmatch(r"[a-zA-Z0-9_./-]+", p) for p in original):
            raise ValueError("Unsupported untracked path in SWE-bench Pro image")
        tools.operations.append({"operation": "image_inventory", "preexisting_untracked": original})
        if original:
            patterns = "".join("/" + path + "\n" for path in original)
            docker(
                "exec",
                "-i",
                "-w",
                "/app",
                tools.container,
                "sh",
                "-c",
                'cat >> "$(git rev-parse --git-path info/exclude)"',
                data=("\n" + patterns).encode(),
            )

    def collect(self, tools, config):
        if tools.changed:
            tools.git("add", "-f", "--", *sorted(tools.changed))
        docker("exec", tools.container, "bash", "-c", self.capture)
        return docker("exec", tools.container, "cat", "/logs/agent/model.patch").stdout

    def grade(self, task, image, art, v):
        return self._grade(task,image,art,v,check_startup=True)

    def _gold_control(self,task,image):
        key = task.task_id, image
        if key not in self._gold_controls:
            root = self.root/'gold-controls'/uuid4().hex
            artifacts = root/'artifacts'; artifacts.mkdir(parents=True)
            logs = root/'verifier'; logs.mkdir()
            gold = Path(task.env)/'solution/gold_patch.diff'
            shutil.copyfile(gold,artifacts/'model.patch')
            measured = self._grade(task,image,artifacts,logs,check_startup=False)
            if measured.get('resolved') is not True or measured['rewards']['reward']!=1:
                raise RuntimeError('Native gold control failed; test startup cannot be attributed to the submitted implementation')
            receipt = root/'result.json'
            write_json(receipt,dict(scope='judge_only_gold_healthcheck',model_calls=0,
                task_id=task.task_id,task_checksum=task.metadata['task_checksum'],image_id=image,
                gold_patch_sha256=sha256(gold.read_bytes()).hexdigest(),result=measured))
            self._gold_controls[key] = dict(path=str(receipt),sha256=sha256(receipt.read_bytes()).hexdigest())
        control = self._gold_controls[key]
        if sha256(Path(control['path']).read_bytes()).hexdigest()!=control['sha256']:
            raise ValueError('Native gold-control receipt changed')
        return control

    def _grade(self, task, image, art, v, *, check_startup):
        case = Path(task.env)
        solve = art.parent / "solve"
        agent_dir = solve / case.name / "agent"
        agent_dir.mkdir(parents=True)
        patch = agent_dir / "model.patch"
        shutil.copyfile(art / "model.patch", patch)
        (agent_dir.parent / "result.json").write_text(json.dumps({"task_name": task.task_id}))
        trial = art.parent / "regrade"
        trial.mkdir()
        (trial / "config.json").write_text(json.dumps({"task": {"path": str(case)}}))
        replay = self.replay(logs_dir=trial / "agent", source_job=str(solve), model_name="replay")
        with checkout(
            image, "-v", f"{case.resolve()}/tests:/tests:ro", "-v", f"{v}:/logs/verifier:rw"
        ) as container:
            asyncio.run(replay.run("", ReplayContainer(container, patch), None))
            record = json.loads((trial / "agent/replay.json").read_text())
            has_patch = patch.stat().st_size > 0
            if has_patch and (record.get("patch") != str(patch) or record.get("apply_rc") != 0):
                raise ValueError("Original replay could not apply the submitted patch")
            response = docker("exec", container, "bash", "/tests/test.sh", check=False, timeout=1200)
            (v / "process.log").write_bytes(response.stdout + response.stderr)
            write_json(v/'process.json',dict(returncode=response.returncode,
                stdout_sha256=sha256(response.stdout).hexdigest(),stderr_sha256=sha256(response.stderr).hexdigest()))
            raw = docker("exec", container, "cat", "/tmp/output.json").stdout
            observations = json.loads(raw)
            reward = float((v / "reward.txt").read_text().strip())
            syntax_rejection = None
            setup_rejection = None
            if has_patch and observations["tests"] == [] and reward == 0 and response.returncode == 1:
                if case.name.startswith("instance_NodeBB__NodeBB-"):
                    syntax_rejection = verify_javascript_rejection(container, v)
                elif case.name.startswith("instance_ansible__ansible-"):
                    syntax_rejection = verify_python_rejection(container, v)
            if (check_startup and syntax_rejection is None and setup_only(observations) and reward==0
                    and response.returncode==1 and case.name.startswith('instance_NodeBB__NodeBB-')):
                setup_rejection = startup_failure(v)
        (v / "native-tests.json").write_bytes(raw)
        if setup_rejection is not None:
            setup_rejection = dict(setup_rejection,gold_control=self._gold_control(task,image))
        counts = test_counts(
            json.loads((case / "tests/config.json").read_text()), observations,
            compiler_rejected=syntax_rejection is not None,
            startup_rejected=setup_rejection is not None,
        )
        complete = all(counts[x + "_passed"] == counts[x + "_total"] for x in ("f2p", "p2p"))
        if (
            reward != int(complete)
            or response.returncode != int(not complete)
            or (complete and not has_patch)
        ):
            raise RuntimeError("Native exit status, patch and named tests disagree")
        return {
            "type": "SWEBenchProVerifier",
            "runner": "upstream capture, PatchReplayAgent and original test.sh",
            "evaluator_revision": REVISION,
            "official_evaluation_performed": True,
            "resolved": bool(reward),
            "patch_apply_exit": record.get("apply_rc"),
            "replay_receipt": str(trial / "agent/replay.json"),
            **({"syntax_rejection": syntax_rejection} if syntax_rejection is not None else {}),
            **({'startup_rejection':setup_rejection} if setup_rejection is not None else {}),
            "rewards": {"reward": reward, **counts},
        }


SPEC = PluginSpec(
    "swepro-native-patch",
    "environment",
    SWEProEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Three frozen developer tasks with independent original named tests",
)
