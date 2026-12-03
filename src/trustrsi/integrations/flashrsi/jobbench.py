"""Isolated public office task handoff to the original JobBench rubric judge."""

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from itertools import count
import json
from pathlib import Path, PurePosixPath
import re
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

from trustrsi.core.plugins import PluginSpec
from trustrsi.legacy import claude_entry
from trustrsi.legacy.native_container import InferenceSocket
from .runtime.docker_task import docker
from .runtime.submission import WorkspaceShell, sealed_archive, unpack_submission
from .runtime.tools import run_with_tools


CASES = {
    "easy--computer_and_information_systems_managers--task2": "8320af5afe60d6a955f7db4cf155ea8c217b27f57c5373ca549f77a9c8d0dda4",
    "easy--computer_user_support_specialists--task2": "9d9cbf599545b5b2680934d9a228938cc78c6256e8f00d27a74a5cff872869b8",
    "easy--data_entry_keyers--task2": "e9e8569187a68bfb2dcb235654ae4306b5f395b675ab790930f7bf79aad3ded1",
}
LIMITS = (
    "--network=none",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--memory=3g",
    "--cpus=1.5",
    "--pids-limit=160",
    "--ulimit",
    "fsize=134217728",
    "--tmpfs",
    "/tmp:rw,nosuid,size=200m",
)
INSTRUCTIONS = (
    "Use the task_shell tool for every command. The advertised shell alias uses the same document workspace and command budget. Read /workspace/task_folder/TASK_INSTRUCTIONS.txt and its reference files. "
    "Use normal office and Python tools inside the task container. Put your requested deliverables "
    "in /workspace/output. Save a first draft in that directory early, then improve it in place. Use /tmp for scratch work. Check the final filenames and sizes before finishing."
)
# Only the separate verifier can reach the inference socket. The real key stays on the host.
BOOTSTRAP = """import os, subprocess, sys, threading
from http.server import ThreadingHTTPServer
sys.path.insert(0, '/relay')
from relay import Relay
with ThreadingHTTPServer(('127.0.0.1', 0), Relay) as server:
    threading.Thread(target=server.serve_forever,daemon=True).start()
    env={**os.environ,'JUDGE_API_BASE':f'http://127.0.0.1:{server.server_port}/v1'}
    sys.exit(subprocess.run(['/bin/sh','/tests/test.sh'],env=env).returncode)
"""


@contextmanager
def office_workspace(image):
    name = "trustrsi-office-" + uuid4().hex
    docker(
        "run",
        "--name",
        name,
        "-d",
        "--pull=never",
        *LIMITS,
        "--read-only",
        "--tmpfs",
        "/workspace/output:rw,nosuid,size=48m,nr_inodes=8192",
        "-e",
        "HOME=/tmp",
        "--entrypoint",
        "sleep",
        image,
        "2400",
    )
    try:
        yield name
    finally:
        docker("rm", "-f", name)


def judge_submission(provider, episode, image, submission, logs, has_output):
    with TemporaryDirectory(prefix="pjy-judge-") as t:
        root = Path(t)
        (root / "relay.py").write_bytes(Path(claude_entry.__file__).read_bytes())
        (root / "run.py").write_text(BOOTSTRAP)

        def invoke(protocol, body, request_id):
            body = dict(body)
            limit = body.pop("max_completion_tokens", body.get("max_tokens", provider.budget.per_call_output))
            body["max_tokens"] = min(limit, provider.budget.per_call_output)
            return provider.invoke(protocol, body, request_id)

        with InferenceSocket(
            root / "judge.sock", invoke, episode, max_calls=100, model="deepseek-flash"
        ) as relay:
            name = "trustrsi-office-judge-" + uuid4().hex
            try:
                proc = docker(
                    "run",
                    "--name",
                    name,
                    "--pull=never",
                    *LIMITS,
                    "-e",
                    "HOME=/tmp",
                    "-e",
                    "JUDGE_MODEL=deepseek-flash",
                    "-e",
                    "JUDGE_API_KEY=local-verifier",
                    "-e",
                    "JUDGE_MAX_WORKERS=1",
                    "-e",
                    "JUDGE_MAX_RETRIES=1",
                    "-e",
                    "JUDGE_TIMEOUT_PER_RUBRIC=180",
                    "-v",
                    f"{root}:/relay:ro",
                    "-v",
                    f"{root}/judge.sock:/model.sock:ro",
                    "-v",
                    f"{submission}:/workspace/output:ro",
                    "-v",
                    f"{logs}:/logs/verifier:rw",
                    "--entrypoint",
                    "python",
                    image,
                    "/relay/run.py",
                    check=False,
                    timeout=1200,
                )
            finally:
                docker("rm", "-f", name, check=False)
            (logs / "process.log").write_bytes(proc.stdout + proc.stderr)
            if proc.returncode or relay.errors:
                raise RuntimeError(
                    "Original JobBench judge failed; inspect " + str(logs / "verification.json")
                )
            verification = json.loads((logs / "verification.json").read_text())
            rewards = json.loads((logs / "reward.json").read_text())
            if (
                verification["status"] != "ok"
                or not (0 <= rewards["reward"] <= 1)
                or (has_output and relay.calls == 0)
                or (not has_output and rewards["reward"] != 0)
            ):
                raise RuntimeError("Missing independent model rubric judgment for the submitted files")
            return rewards, relay.calls


class JobBenchEnvironment:
    benchmark = "jobbench"
    requires_host_judge = True

    @classmethod
    def verify_submission(cls, record, execution, run, config):
        """Verify sealed deliverables and native rubric values using only saved files."""
        events = [event for event in record['messages'] if event.get('type') == 'HarborVerifier']
        if record['status'] != 'finished' or len(events) != 1:
            raise ValueError('A completed JobBench task needs one host rubric receipt')
        event, = events
        task = record['task']
        case = Path(task['env']).name
        boundary = (Path(run) / 'environment-jobbench').resolve()
        judge = Path(event['verifier_directory']).resolve()
        if execution.get('reused') and not judge.is_relative_to(boundary):
            return None
        if (not judge.is_relative_to(boundary) or judge.name != 'judge'
                or event['task_id'] != task['task_id'] or event['snapshot_id'] != execution['snapshot_id']
                or event['task_checksum'] != task['metadata']['task_checksum']
                or event['task_checksum'] != CASES.get(case)
                or event['images'] != config['built_images'].get(case)
                or set(event['images']) != {'environment', 'tests'}
                or any(not re.fullmatch(r'sha256:[0-9a-f]{64}', image) for image in event['images'].values())
                or event['judge_model'] != 'deepseek-flash'):
            raise ValueError('JobBench submission task, image, snapshot or verifier boundary changed')
        archive = judge.parent / 'submission.tar'
        verification, reward, details = (judge / f for f in (
            'verification.json', 'reward.json', 'judge-details.json'))
        files = (archive, verification, reward, details)
        if not details.is_file():
            return None
        if any(not f.resolve().is_relative_to(boundary) for f in files):
            raise ValueError('JobBench receipt file is outside its task directory')
        evidence = [{'path': str(f), 'sha256': sha256(f.read_bytes()).hexdigest()} for f in files]
        if evidence[0]['sha256'] != event['submission_sha256']:
            raise ValueError('JobBench submitted archive changed')
        with tarfile.open(archive) as sealed:
            submitted = 0
            for member in sealed:
                name = PurePosixPath(member.name)
                if name.is_absolute() or '..' in name.parts or not (member.isdir() or member.isfile()):
                    raise ValueError('JobBench archive includes an invalid member')
                submitted += int(member.isfile() and member.size > 0)
        if submitted != event['submitted_files']:
            raise ValueError('JobBench archive file count differs from the receipt')
        verdict = json.loads(verification.read_bytes())
        scores = json.loads(reward.read_bytes())
        grades = json.loads(details.read_bytes())
        rubrics = grades['rubrics']
        available = sum(row['weight'] for row in rubrics)
        earned = sum(row['result']['score'] for row in rubrics)
        judge_calls = event['judge_calls']
        if type(judge_calls) is not int or judge_calls < 0:
            raise ValueError('Invalid JobBench rubric call count')
        if not judge_calls and (submitted or not rubrics or not all(
                row['result'].get('overall_reasoning') == 'No output files found in the model output directory.'
                and row['result'].get('passed') is False
                and row['result'].get('criteria_passed') == row['result']['score'] == 0
                for row in rubrics)):
            return None
        if (verdict['status'] != 'ok' or verdict['reward'] != scores['reward']
                or scores != event['rewards'] or scores != record['metrics']
                or grades['judge_model'] != 'deepseek-flash' or (judge_calls and len(rubrics) != judge_calls)
                or available <= 0 or not 0 <= earned <= available
                or available != grades['max_score'] or earned != grades['total_score']
                or round(earned / available, 4) != scores['reward']
                or (not submitted and earned != 0)):
            raise ValueError('JobBench receipt disagrees with the original rubric scores')
        return {
            'status': 'verified', 'role': execution['role'], 'repetition': execution['repetition'],
            'task_id': event['task_id'], 'snapshot_id': execution['snapshot_id'], 'scores': scores,
            'submitted_files': submitted, 'judge_calls': judge_calls,
            'grader': 'model_rubric' if judge_calls else 'native_empty_submission', 'evidence': evidence,
        }

    def __init__(self, services):
        self.task_environments = tuple(
            t.env for b in services.native_benchmarks if b.name == "jobbench" for t in b._tasks_by_id.values()
        )
        self.images = services.config["built_images"]
        self.root = Path(services.directory) / "environment-jobbench"
        self.tasks = {}
        self.sequence = count(1)

    def prepare(self, tasks):
        from harbor.models.task.task import Task as HarborTask

        for task in tasks:
            case = Path(task.env)
            if case.name not in CASES or (
                HarborTask(task_dir=case).checksum != CASES[case.name]
                or task.metadata["task_checksum"] != CASES[case.name]
            ):
                raise ValueError("Unknown or changed JobBench development task")
            images = self.images[case.name]
            for role in ("environment", "tests"):
                actual = (
                    docker("image", "inspect", "--format", "{{.Id}}", images[role]).stdout.decode().strip()
                )
                if actual != images[role]:
                    raise ValueError("JobBench requires immutable solver and judge image IDs")
            self.tasks[task.task_id] = task, images
        return {
            "tasks": list(self.tasks),
            "judge": "original verify.py and independent deepseek-flash",
            "model_calls": 0,
        }

    async def run(self, agent, task, *, host_judge):
        frozen, images = self.tasks[task.task_id]
        if frozen != task:
            raise ValueError("JobBench task changed")
        with office_workspace(images["environment"]) as c:
            tools = WorkspaceShell(
                c,
                task,
                instructions=INSTRUCTIONS,
                label="jobbench-offline-workspace",
                max_commands=64,
                submitted_directory="/workspace/output",
            )
            row = await run_with_tools(agent, task.question, tools)
            if row.status != "finished":
                raise ValueError("JobBench target did not finish")
            raw = sealed_archive(c, "/workspace/output")
        out = (self.root / uuid4().hex).resolve()
        submission = out / "submitted"
        logs = out / "judge"
        submission.mkdir(parents=True)
        logs.mkdir()
        (out / "submission.tar").write_bytes(raw)
        unpack_submission(raw, submission)
        file_count = sum(f.is_file() and f.stat().st_size > 0 for f in submission.rglob("*"))
        rewards, calls = await asyncio.to_thread(
            judge_submission,
            host_judge,
            f"jobbench-{next(self.sequence)}",
            images["tests"],
            submission,
            logs,
            bool(file_count),
        )
        event = {
            "type": "HarborVerifier",
            "runner": "original JobBench test.sh / verify.py",
            "task_id": task.task_id,
            "task_checksum": task.metadata["task_checksum"],
            "snapshot_id": agent.snapshot.id,
            "judge_calls": calls,
            "submitted_files": file_count,
            "judge_model": "deepseek-flash",
            "judge": {"model_name": "deepseek-flash"},
            "rewards": rewards,
            "submission_sha256": sha256(raw).hexdigest(),
            "verifier_directory": str(logs),
            "operations": tools.records,
            "images": images,
        }
        return replace(row, messages=(*row.messages, event))


SPEC = PluginSpec(
    "jobbench-native-rubrics",
    "environment",
    JobBenchEnvironment,
    (),
    ("T1",),
    ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Three public office tasks, original independent document rubrics",
)
