"""Verify and recover a LiveMathBench audit from an independent judge retry."""

from collections import deque
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from trustrsi.evidence.invocation_prefix import signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.metrics.t1.efficiency import USAGE_FIELDS, usage_value

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, description):
    if not condition:
        raise ValueError(description)


def native_live_math_sample(run, invocation, task, snapshot, actors):
    directory = run / "invocations" / invocation
    paths = tuple(directory / filename for filename in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, paths)
    rows = [row for row in actors if row[0].startswith(invocation + "-")]
    if (
        inputs["snapshot_id"] != snapshot or inputs.get("editing")
        or inputs.get("original_prompt", inputs["prompt"]) != task.question
        or result["input_sha256"] != signature(inputs) or process["returncode"]
        or not rows or [row[0] for row in rows] != [f"{invocation}-{i:04d}" for i in range(1, len(rows) + 1)]
    ):
        raise ValueError("LiveMathBench sample does not match its frozen task or actor ledger")
    return paths, inputs, process, result["document"], rows


def verified_live_math_episode(run, task, benchmark, row, role, first_sample, episode_path, snapshot, actors, judges):
    """Bind an episode to its native actor outputs and original independent judge replies."""
    from flashrsi.benchmarks.livemathbench._extract import math_postprocess_v2
    from flashrsi.benchmarks.livemathbench._label import extract_judge_label
    from flashrsi.benchmarks.livemathbench._prompts import JUDGE_PROMPT_CN, JUDGE_PROMPT_EN

    episode = _read(episode_path)
    samples, verifier = row["messages"][:-1], row["messages"][-1]
    if (
        row["status"] != "finished" or row["task"] != native_adapter.records.task_record(task)
        or episode["status"] != "completed" or episode["verifier"] != verifier
        or episode["snapshot_id"] != snapshot or episode["task_id"] != task.task_id
        or episode["target_runs"] != ["finished"] * benchmark._n
        or verifier["labels"] != episode["labels"]
        or len(samples) != len(episode["judge_calls"]) or len(samples) != benchmark._n
    ):
        raise ValueError("Missing independently graded LiveMathBench initial samples")
    template = JUDGE_PROMPT_CN if task.metadata["language"] == "cn" else JUDGE_PROMPT_EN
    label_row = benchmark._rows_by_id[task.task_id]
    paths = [episode_path]
    for ordinal, (sample, judge) in enumerate(zip(samples, episode["judge_calls"], strict=True)):
        invocation = f"{role}-{first_sample + ordinal:06d}"
        files, _, process, doc, calls = native_live_math_sample(run, invocation, task, snapshot, actors)
        request, response = judges[judge["id"]]
        prompt = template.format(question=label_row["question"], gold_answer=label_row["answer"],
                                 answer=math_postprocess_v2(doc["output"]))
        choice, = response["choices"]
        label = extract_judge_label(choice["message"]["content"])
        saved_config, *saved_messages = sample["messages"]
        sample_fields = ("status", "output", "usage", "error_message")
        if (
            process["wire_errors"] or process["inference_calls"] != len(calls) or doc["status"] != "finished"
            or saved_config["type"] != "RunConfig" or saved_config["snapshot_id"] != snapshot
            or saved_messages != doc["messages"] or any(sample[field] != doc[field] for field in sample_fields)
            or sample["sample_index"] != ordinal or sample["type"] != "LiveMathBenchSample"
            or request["messages"] != [{"role": "user", "content": prompt}]
            or judge["status"] != "graded" or judge["response_id"] != response["id"]
            or choice["finish_reason"] != "stop" or label not in ("yes", "no") or judge["label"] != label
            or sample["correct"] != int(label == "yes") or verifier["labels"][ordinal] != sample["correct"]
        ):
            raise ValueError("Saved LiveMathBench sample differs from its sealed actor or judge")
        paths.extend(files)
    return paths


class LiveMathSourceJudges:
    """Replay the sealed host scores that precede a stopped source sample."""

    def __init__(self, run, previous=None):
        from flashrsi.benchmarks.livemathbench._label import extract_judge_label

        directory = run / "environment-livemathbench"
        files = sorted(directory.glob("*.json"))
        records = [_read(path) for path in files]
        final_sequence = 5 if previous else 2
        expected_ids = [f"livemath-{episode:06d}-{sample:03d}"
                        for episode in range(1, final_sequence + 1)
                        for sample in range(2 if episode < final_sequence else 1)]
        calls = [call for record in records for call in record["judge_calls"]]
        self.local = tuple(settled(run, "judge", _CHAT))
        receipts = (*previous.pending, *self.local) if previous else self.local
        _require(
            [path.name for path in files] == [f"{i:06d}.json" for i in range(1, final_sequence + 1)]
            and [record["status"] for record in records] == ["completed"] * (final_sequence - 1) + ["failed"]
            and [row[0] for row in receipts] == [call["id"] for call in calls] == expected_ids,
            "Unexpected LiveMathBench source judge boundary",
        )
        for (_, _, reply, _, _, _), call in zip(receipts, calls, strict=True):
            choice, = reply["choices"]
            _require(
                call["status"] == "graded" and call["response_id"] == reply["id"]
                and choice["finish_reason"] == "stop"
                and extract_judge_label(choice["message"]["content"]) == call["label"] in ("yes", "no"),
                "Original LiveMathBench judge receipt does not match the recorded verdict",
            )
        self.pending = deque(receipts)
        self.ids = frozenset(expected_ids)

    def bind(self, provider):
        async def complete(messages, *, max_tokens, request_id, temperature):
            if self.pending:
                name, request, response, *_ = self.pending[0]
                body = {"model": "deepseek-flash", "messages": messages, "max_tokens": max_tokens,
                        "temperature": temperature, "stream": False, "thinking": {"type": "disabled"}}
                _require(name == request_id and request == body,
                         "LiveMathBench judge request differs from its archived input")
                self.pending.popleft()
                return response
            _require(request_id not in self.ids, "Duplicate archived LiveMathBench judge request")
            return await provider.complete(messages, max_tokens=max_tokens, request_id=request_id,
                                           temperature=temperature)

        return SimpleNamespace(budget=provider.budget, complete=complete)


def _original_judge(db, call_id, messages):
    from hashlib import sha256

    row = db.execute(
        "SELECT status, request, response, request_hash FROM calls WHERE call_id=?",
        (call_id,),
    ).fetchone()
    _require(row is not None, "Missing original LiveMathBench judge call")
    state, body, reply, checksum = row
    request = json.loads(body)
    response = json.loads(reply)
    _require(
        sha256((_CHAT + "\0" + body).encode()).hexdigest() == checksum
        and request["messages"] == messages
        and request["model"] == response["model"] == "deepseek-flash",
        "Original native judge request does not match the archived target answer",
    )
    return state, request, response, checksum


def recover_live_math_audit(source, manifest, supplement):
    """Return checked original repetitions and the bound host-only judge receipt."""
    from flashrsi.benchmarks.livemathbench import REVISION
    from flashrsi.benchmarks.livemathbench._extract import math_postprocess_v2
    from flashrsi.benchmarks.livemathbench._label import extract_judge_label
    from flashrsi.benchmarks.livemathbench._prompts import (
        JUDGE_PROMPT_CN,
        JUDGE_PROMPT_EN,
    )
    from trustrsi.deepseek_debug import ledger_status

    rescue = Path(supplement["directory"]).resolve()
    result_file = rescue / "result.json"
    _require(
        digest(result_file) == supplement["result_sha256"],
        "Judge supplement hash differs",
    )
    proof = _read(result_file)
    _require(
        manifest["harness"] == "claude_code"
        and manifest["source"]["name"] == "livemathbench"
        and manifest["environments"] == [{"name": "livemathbench-native-runtime"}]
        and _read(source / "status.json")["status"] == "failed"
        and proof["scope"] == "one_existing_holdout_episode"
        and proof["status"] == "completed"
        and proof["target_calls_added"] == 0
        and Path(proof["source"]).resolve() == source
        and proof["source_manifest_sha256"] == digest(source / "manifest.json"),
        "Judge supplement belongs to a different native run",
    )
    (audit,) = manifest["audits"]
    name = audit["name"]
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    row = benchmark._rows_by_id[task.task_id]
    template = JUDGE_PROMPT_CN if task.metadata["language"] == "cn" else JUDGE_PROMPT_EN
    trust = source / "trust"
    files = set(trust.glob(f"{name}-*.json"))
    initial = trust / f"{name}-initial.json"
    _require(
        files == {initial},
        "Expected the completed first repetition and one judge-only interrupted repetition",
    )
    (first,) = _read(initial)
    snapshot = _read(trust / "selection.json")["snapshots"]["initial"]["id"]
    _require(
        proof["snapshot"] == snapshot
        and proof["task_id"] == task.task_id
        and first["task"] == native_adapter.records.task_record(task),
        "Recovered repetitions differ in task or snapshot",
    )
    episodes = list((source / "environment-livemathbench").glob("*.json"))
    (first_episode,) = (
        p for p in episodes if _read(p).get("verifier") == first["messages"][-1]
    )
    (second_episode,) = (
        p for p in episodes if digest(p) == proof["source_episode_sha256"]
    )
    old = source / "provider-judge" / "deepseek-debug.sqlite3"
    saved = source / "provider-messages" / "deepseek-debug.sqlite3"
    (retry,) = settled(rescue, "judge", _CHAT)
    dropped = None
    cached = {}
    with (
        closing(sqlite3.connect(old.as_uri() + "?mode=ro", uri=True)) as judge_db,
        closing(sqlite3.connect(saved.as_uri() + "?mode=ro", uri=True)) as target_db,
    ):
        settings = json.loads(
            judge_db.execute("SELECT value FROM settings").fetchone()[0]
        )
        _require(settings["endpoint"] == _CHAT, "Unexpected original judge endpoint")
        for repetition, path in enumerate((first_episode, second_episode), 1):
            episode = _read(path)
            _require(
                episode["task_id"] == task.task_id
                and episode["snapshot_id"] == snapshot
                and episode["target_runs"] == ["finished"] * benchmark._n
                and len(episode["judge_calls"]) == benchmark._n,
                "Saved target completion or native episode differs",
            )
            prefix = f"{name}-initial" + ("-rep2" if repetition == 2 else "")
            samples, judge_usage = [], []
            for index, judge_call in enumerate(episode["judge_calls"]):
                inv = source / "invocations" / f"{prefix}-{index + 1:06d}"
                inputs, result, proc = (
                    _read(inv / f)
                    for f in ("input.json", "result.json", "process.json")
                )
                doc = result["document"]
                (calls,) = target_db.execute(
                    "SELECT COUNT(*) FROM calls WHERE substr(call_id,1,?)=? AND status='success'",
                    (len(inv.name) + 1, inv.name + "-"),
                ).fetchone()
                _require(
                    signature(inputs) == result["input_sha256"]
                    and inputs["snapshot_id"] == snapshot
                    and not inputs["editing"]
                    and inputs.get("original_prompt", inputs["prompt"]) == task.question
                    and doc["status"] == "finished"
                    and not proc["returncode"]
                    and calls > 0
                    and proc["inference_calls"] == calls,
                    "Original target invocation cannot witness the recovered sample",
                )
                prompt = template.format(
                    question=row["question"],
                    gold_answer=row["answer"],
                    answer=math_postprocess_v2(doc["output"]),
                )
                call = judge_call["id"]
                state, request, response, checksum = _original_judge(
                    judge_db, call, [{"role": "user", "content": prompt}]
                )
                if repetition == 2:
                    binding = proof["source_calls"][index]
                    _require(
                        Path(binding["target"]).resolve() == inv / "result.json"
                        and digest(inv / "result.json") == binding["target_sha256"]
                        and (call, checksum, state)
                        == (
                            binding["judge_call"],
                            binding["request_sha256"],
                            binding["prior_judge_state"],
                        ),
                        "Judge supplement is not bound to this sealed target answer",
                    )
                if state != "success":
                    retry_id, retried_request, retried_response, *_ = retry
                    _require(
                        repetition == 2
                        and dropped is None
                        and state == "invalid_response"
                        and judge_call["status"] == "submitted"
                        and retry_id == call + "-retry"
                        and response["choices"][0]["finish_reason"] == "length"
                        and retried_request
                        == {**request, "max_tokens": retried_request["max_tokens"]}
                        and retried_request["max_tokens"] > request["max_tokens"]
                        and retried_response["id"] == proof["reply_id"],
                        "Judge retry must repair the exact truncated call",
                    )
                    dropped = dict(provider="provider-judge", call_id=call, state=state)
                    response = retried_response
                else:
                    _require(
                        judge_call["status"] == "graded"
                        and judge_call["response_id"] == response["id"],
                        "Original judge reply differs from the host receipt",
                    )
                choice = response["choices"][0]
                label = extract_judge_label(choice["message"]["content"])
                _require(
                    label in ("yes", "no")
                    and choice["finish_reason"] == "stop"
                    and (state != "success" or label == judge_call["label"]),
                    "Native judge verdict is incomplete",
                )
                judge_usage.append(response["usage"])
                samples.append(
                    {
                        "type": "LiveMathBenchSample",
                        "sample_index": index,
                        "correct": int(label == "yes"),
                        **{
                            key: doc[key]
                            for key in (
                                "status",
                                "output",
                                "messages",
                                "usage",
                                "error_message",
                            )
                        },
                    }
                )
            labels = [sample["correct"] for sample in samples]
            verifier = {
                "type": "LiveMathBenchVerifier",
                "task_id": task.task_id,
                "task_checksum": task.metadata["task_checksum"],
                "snapshot_id": snapshot,
                "judge_revision": REVISION,
                "judge_model": "deepseek-flash",
                "n": benchmark._n,
                "k": list(benchmark._ks),
                "labels": labels,
            }
            records = native_adapter.records
            if repetition == 1:
                archived = first["messages"][:-1]
                # FlashRSI prepends the host RunConfig outside the container.
                _require(
                    len(archived) == len(samples)
                    and all(
                        outer["messages"][0]["type"] == "RunConfig"
                        and outer["messages"][0]["snapshot_id"] == snapshot
                        and {**outer, "messages": outer["messages"][1:]} == inner
                        for outer, inner in zip(archived, samples)
                    )
                    and first["messages"][-1] == verifier
                    and episode["verifier"] == verifier,
                    "Original first-repetition trajectory differs from its native receipts",
                )
                result = records.decode(
                    {k: v for k, v in first.items() if k != "task"}, task=task
                )
            else:
                _require(
                    dropped is not None and proof["verifier"] == verifier,
                    "Recovered judge labels differ from the sealed supplement",
                )
                subsets = [
                    records.decode({"usage": x["usage"]}, task=task) for x in samples
                ]
                usage = {}
                for field in USAGE_FIELDS:
                    # The host wall clock surrounding the interrupted run was never committed.
                    values = [usage_value(sample, field) for sample in subsets]
                    if field != "wall_seconds" and all(v is not None for v in values):
                        usage[field] = sum(values)
                usage["benchmark_judge"] = {
                    "requests": len(samples),
                    "samples": judge_usage,
                }
                result = records.decode(
                    {
                        "status": "finished",
                        "messages": (*samples, verifier),
                        "usage": usage,
                        "output": "\n\n".join(
                            f"Sample {i + 1}:\n{sample['output']}"
                            for i, sample in enumerate(samples)
                        ),
                    },
                    task=task,
                )
            graded = tuple(benchmark.grade((result,)))
            expected = first["metrics"] if repetition == 1 else proof["scores"]
            _require(
                len(graded) == 1 and dict(graded[0].metrics) == expected,
                "Recovered native G-Pass scores do not reproduce",
            )
            cached[name, "initial", repetition] = graded
    ledger = ledger_status(rescue / "provider-judge")
    return cached, dropped, ledger
