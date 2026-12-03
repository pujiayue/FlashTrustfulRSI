"""Reuse a witnessed AppWorld baseline before repeating an interrupted candidate."""

from collections import Counter, deque
from dataclasses import replace
import json
from pathlib import Path

from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend, signature
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

_CHAT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _witnessed_episode(benchmark, task, record, path, snapshot, max_turns, calls):
    files = tuple(path / name for name in ("input.json", "process.json", "result.json"))
    inputs, process, result = map(_read, files)
    document = result["document"]
    verdict = record["messages"][-1]
    _require(
        inputs["snapshot_id"] == snapshot
        and inputs["config"]["max_turns"] == max_turns
        and inputs["environment"] == {"task_id": task.task_id}
        and inputs.get("original_prompt", inputs["prompt"]) == task.question
        and result["input_sha256"] == signature(inputs)
        and not process["returncode"]
        and process["inference_calls"] == calls > 0
        and record["task"] == native_adapter.records.task_record(task)
        and verdict["type"] == "AppWorldVerifier"
        and verdict["task_id"] == task.task_id
        and verdict["task_checksum"] == task.metadata["task_checksum"]
        and verdict["snapshot_id"] == snapshot
        and verdict["official_evaluation_performed"] is True
        and record["messages"][0]["snapshot_id"] == snapshot
        and record["messages"][1:-1] == document["messages"]
        and document["status"] == "finished"
        and all(
            record[k] == document[k]
            for k in ("status", "output", "usage", "error_message")
        ),
        "Archived AppWorld episode differs from its independent native receipts",
    )
    trajectory = native_adapter.records.decode(
        {k: v for k, v in record.items() if k != "task"}, task=task
    )
    (graded,) = benchmark.grade((trajectory,))
    _require(
        dict(graded.metrics) == record["metrics"], "AppWorld native scores changed"
    )
    return graded, files


def _appworld_tool_failure_counts(document, requests):
    """Count native tool errors that reached the next settled actor request."""
    ordinal, errors = 0, Counter()
    marker = 'RuntimeError: Tenant tool failed: '
    code = {'error': {'message': 'RuntimeError', 'type': 'ftrsi_inference_error'}}
    for event in document['messages']:
        if event.get('type') == 'api_request':
            ordinal += 1
        if event.get('role') != 'tool' or not isinstance(event.get('content'), str):
            continue
        try:
            payload = json.loads(event['content'])
        except json.JSONDecodeError:
            continue
        output = payload.get('output') if isinstance(payload, dict) else None
        if not isinstance(output, str) or marker not in output:
            continue
        _require(0 < ordinal < len(requests), 'AppWorld tool error has no subsequent model receipt')
        originals = [row for row in requests[ordinal][1]['messages'] if row.get('role') == 'tool'
                     and row.get('tool_call_id') == event['tool_call_id'] and row.get('content') == event['content']]
        _require(len(originals) == 1, 'AppWorld tool error changed before the next model request')
        for line in output.splitlines():
            if marker not in line:
                continue
            value, _ = json.JSONDecoder().raw_decode(line.split(marker, 1)[1].lstrip())
            _require(value == code, 'Unexpected original AppWorld tool error')
            errors[ordinal] += 1
    _require(ordinal == len(requests), 'AppWorld trajectory request count differs from the settled calls')
    return errors


class _AppWorldContrastArchive:
    """Restore graded contrast episodes in order, including witnessed tool failures."""

    auxiliary = ()
    worker_reply_rule = 'identical_json_repeat'

    def __init__(self, source, old):
        benchmark = create_benchmark(old['source'])
        splits = benchmark.load()
        _require(not splits['test'], 'AppWorld optimizer must only see development tasks')
        tasks = {task.task_id: task for split in ('train', 'dev') for task in splits[split]}
        environment, = old['environments']
        _require(environment['name'] == 'appworld-native-api', 'Expected the original AppWorld grader')
        events = _read(source / 'trust/events.json')
        _require([(event['kind'], event['native_sequence']) for event in events]
                 == [('contrast', 1), ('contrast', 2), ('contrast_groups', 3), ('worker', 4)],
                 'Expected the two graded AppWorld contrasts and one interrupted analysis')
        self.entries, self.receipts, self.proof = {}, deque(), []
        paid = tuple(settled(source, 'chat', _CHAT))
        snapshot = native_adapter.snapshots.load_verified(source / 'trust/initial.json').id
        for index in (1, 2):
            trace = source / 'trust/native/trajectories' / f'{index:05d}-contrast.json'
            native = _read(trace)
            row, = native['trajectories']
            task = tasks[row['task']['task_id']]
            name = f'source-{index:06d}'
            folder = source / 'invocations' / name
            calls = [call for call in paid if call[0].startswith(name + '-')]
            _require(bool(calls) and [call[0] for call in calls] ==
                     [f'{name}-{i:04d}' for i in range(1, len(calls) + 1)], 'AppWorld source calls are not contiguous')
            graded, files = _witnessed_episode(benchmark, task, row, folder, snapshot,
                                                old['target']['max_turns'], len(calls))
            document = _read(folder / 'result.json')['document']
            process = _read(folder / 'process.json')
            final, = calls[-1][2]['choices']
            verdict = row['messages'][-1]
            _require(final['finish_reason'] == 'stop' and not final['message'].get('tool_calls')
                     and final['message']['content'] == document['output'] and native['snapshot_id'] == snapshot
                     and verdict['image_id'] == environment['image'] and verdict['appworld_version'] == '0.1.3.post1'
                     and type(verdict['success']) is bool,
                     'The original AppWorld grade differs from its task image or final model response')
            failures = process['wire_errors']
            _require(all(entry.keys() == {'error_type', 'calls'} and entry['error_type'] == 'RuntimeError'
                         and type(entry['calls']) is int for entry in failures)
                     and Counter(entry['calls'] for entry in failures) == _appworld_tool_failure_counts(document, calls),
                     'The original AppWorld tool failures are not fully witnessed')
            witnesses = {str(path): digest(path) for path in (*files, trace)}
            self.entries[name] = (len(calls), process)
            self.receipts.append((snapshot, graded, witnesses))
            self.proof.append({'invocation': name, 'task_id': task.task_id, 'score': dict(graded.metrics),
                               'official_actor_calls': len(calls), 'observed_tool_failures': len(failures),
                               'files': witnesses})

    def confirm_paid_invocation(self, folder, process, count):
        _require(self.entries.pop(folder.name, None) == (count, process),
                 'Unexpected or changed AppWorld source invocation')

    def bind(self, runtime):
        async def run(agent, task):
            if not self.receipts:
                return await runtime(agent, task)
            snapshot, row, witnesses = self.receipts[0]
            _require(agent.snapshot.id == snapshot and task == row.task, 'AppWorld contrast task or snapshot changed')
            _require(all(digest(Path(path)) == value for path, value in witnesses.items()),
                     'AppWorld contrast result changed after verification')
            self.receipts.popleft()
            return row

        return run


class AppWorldAnalysisPrefix(InvocationPrefix):
    """Reuse the original contrasts and losslessly normalize a repeated analysis reply."""

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding['directory']).resolve()
        path = source / 'manifest.json'
        old = _read(path)
        correction = binding.get('worker_reply_repair')
        _require(set(binding) == {'directory', 'manifest_sha256', 'appworld_analysis_prefix', 'worker_reply_repair'}
                 and binding['appworld_analysis_prefix'] is True and digest(path) == binding['manifest_sha256']
                 and (old['source']['name'], old['harness'], old['algorithm']['name']) == ('appworld', 'hermes', 'modular_rsi')
                 and old['scope'] == 'development_only' and old['formal_data_used'] is False
                 and _read(source / 'status.json')['status'] == 'failed'
                 and correction == {'invocation': 'worker-000001', 'rule': 'identical_json_repeat'},
                 'Expected the original AppWorld analysis interruption')
        self.archive = _AppWorldContrastArchive(source, old)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        _require(not self.archive.entries, 'Unmatched original AppWorld source calls')

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def verify_history(self, trust):
        _require(not self.archive.receipts, 'Original AppWorld source episodes were not consumed')
        super().verify_history(trust)
        write_json(trust / 'continued-appworld-analysis.json', {'source': str(self.source),
                   'source_episodes': self.archive.proof, 'reused_worker_invocations': len(self.used),
                   'scope': 'development_only'})


class AppWorldSourcePrefix:
    """Replay only the native baseline and settled text worker of a failed OPRO run."""

    def __init__(self, binding, recipe, image, upstream):
        source = self.source = Path(binding["directory"]).resolve()
        original = source / "manifest.json"
        old, state = _read(original), _read(source / "status.json")
        _require(
            digest(original) == binding["manifest_sha256"]
            and old["image"] == image
            and old["model"] == "deepseek-flash"
            and old["upstream_commit"] == upstream
            and old["source"]["name"] == "appworld"
            and old["harness"] == "pi"
            and old["algorithm"]["name"] == "opro"
            and old["worker"]["type"] == "llm"
            and old["runs_formal_eval"] is False
            and not old.get("invocation_prefix")
            and state["status"] == "failed"
            and state["error"].endswith("Pi reached max_turns")
            and not (source / "trust/selection.json").exists(),
            "Expected an official interrupted AppWorld OPRO development run",
        )
        limit = binding["appworld_turn_limit"]
        _require(
            type(limit) is int
            and old["target"]["max_turns"] < limit <= 64
            and recipe["target"] == {**old["target"], "max_turns": limit},
            "Only the bounded AppWorld candidate turn allowance may change",
        )
        for key, value in recipe.items():
            if key not in ("target", "invocation_prefix"):
                _require(old.get(key) == value, f"AppWorld continuation changed {key}")

        events = self.events = source / "trust/events.json"
        self.history_hash = digest(events)
        _require(
            [(e["kind"], e["native_sequence"]) for e in _read(events)]
            == [("baseline", 1), ("worker", 2)],
            "Expected an archived baseline with exactly one text-worker observation",
        )
        traces = source / "trust/native/trajectories"
        baseline = _read(traces / "00001-baseline.json")
        records = baseline["trajectories"]
        bench = create_benchmark(old["source"])
        splits = bench.load()
        tasks = {
            task.task_id: task for split in ("train", "dev") for task in splits[split]
        }
        self.cached = {}
        self.witnesses = {}
        self.worker_calls = {}
        self.usage = dict(requests=0, input_tokens=0, output_tokens=0)
        target_calls = Counter()
        for call, query, answer, tokens_in, tokens_out, _ in settled(
            source, "chat", _CHAT
        ):
            self.usage["requests"] += 1
            self.usage["input_tokens"] += tokens_in
            self.usage["output_tokens"] += tokens_out
            if call.startswith("source-"):
                role = call.rsplit("-", 1)[0]
                target_calls[role] += 1
            else:
                _require(
                    call == "text-worker-00000001", "Unexpected AppWorld worker request"
                )
                self.worker_calls[call] = query, answer
        _require(
            len(self.worker_calls) == 1, "Missing settled AppWorld text-worker reply"
        )
        self.worker_ids = frozenset(self.worker_calls)
        self.spent = settled_spend(source, self.usage["requests"])
        snapshot = baseline["snapshot_id"]
        initial = native_adapter.snapshots.load_verified(
            source / "trust/initial.json", snapshot_id=snapshot
        )
        _require(
            bool(initial) and records,
            "Missing initial AppWorld snapshot or baseline rows",
        )
        invocations = source / "invocations"
        for i, record in enumerate(records, 1):
            name = f"source-{i:06d}"
            task = tasks[record["task"]["task_id"]]
            graded, files = _witnessed_episode(
                bench,
                task,
                record,
                invocations / name,
                snapshot,
                old["target"]["max_turns"],
                target_calls.pop(name),
            )
            key = snapshot, task.task_id
            _require(key not in self.cached, "Duplicate AppWorld baseline task")
            self.cached[key] = graded
            self.witnesses[key] = {str(p.relative_to(source)): digest(p) for p in files}
        _require(
            target_calls
            and (last := invocations / max(target_calls)).is_dir()
            and _read(last / "result.json")["document"]["error_message"]
            == "Pi reached max_turns",
            "AppWorld interruption did not follow the witnessed baseline",
        )
        self.consumed = []

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_calls, self.worker_ids)

    def remaining_budget(self, budget):
        return replace(
            budget, **{k: getattr(budget, k) - v for k, v in self.usage.items()}
        )

    def bind(self, runtime):
        async def run(agent, task):
            if not self.cached:
                return await runtime(agent, task)
            key = agent.snapshot.id, task.task_id
            if key not in self.cached:
                raise ValueError(
                    "Unexpected task order before the archived AppWorld baseline ended"
                )
            row = self.cached.pop(key)
            self.consumed.append(
                {
                    "snapshot_id": key[0],
                    "task_id": key[1],
                    "witnesses": self.witnesses[key],
                }
            )
            return row

        return run

    def verify_history(self, trust):
        current = _read(trust / "events.json")
        previous = _read(self.events)
        _require(
            not self.cached
            and not self.worker_calls
            and digest(self.events) == self.history_hash
            and current[: len(previous)] == previous,
            "The resumed AppWorld native history diverged from the sealed baseline",
        )
        write_json(
            trust / "continued-prefix.json",
            {
                "source": str(self.source),
                "original_events_sha256": self.history_hash,
                "replayed_events": len(previous),
                "reused_episodes": self.consumed,
            },
        )


def _verify_resumed_pi_source(run, config):
    prefix = config["invocation_prefix"]
    original = Path(prefix["directory"]).resolve()
    old = _read(original / "manifest.json")
    for key in (
        "algorithm",
        "source",
        "audits",
        "environments",
        "budget",
        "data_sha256",
        "worker",
    ):
        _require(
            config.get(key) == old.get(key), f"AppWorld source lineage differs at {key}"
        )
    AppWorldSourcePrefix(
        prefix,
        {**old, "target": config["target"], "invocation_prefix": prefix},
        config["image"],
        config["upstream_commit"],
    )
    native = run / "trust/native/trajectories"
    prior = original / "trust/native/trajectories"
    _require(
        _read(native / "00001-baseline.json") == _read(prior / "00001-baseline.json"),
        "Resumed AppWorld baseline differs from the witnessed source",
    )
    new_worker, old_worker = (
        _read(path / "00002-worker.json") for path in (native, prior)
    )
    _require(
        new_worker["prompt"] == old_worker["prompt"]
        and new_worker["trajectory"]["output"] == old_worker["trajectory"]["output"]
        and new_worker["trajectory"]["status"] == "finished",
        "Resumed AppWorld worker differs from the witnessed source",
    )


def _verify_interrupted_holdout(run, config, task, snapshot, calls, *, arm="selected"):
    invocation = f"{config['audits'][0]['name']}-{arm}-000001"
    path = run / "invocations" / invocation
    inputs, process, result = (_read(path / name) for name in ("input.json", "process.json", "result.json"))
    document = result["document"]
    turns = config["target"]["max_turns"]
    _require(
        inputs["snapshot_id"] == snapshot
        and inputs["environment"] == {"task_id": task.task_id}
        and inputs.get("original_prompt", inputs["prompt"]) == task.question
        and inputs["config"]["max_turns"] == turns
        and signature(inputs) == result["input_sha256"]
        and process["returncode"] == 0
        and not process.get("wire_errors")
        and process["inference_calls"] == calls[invocation] > 0
        and document["status"] == "error",
        "The interrupted AppWorld holdout does not match its audited snapshot",
    )
    if config["harness"] == "pi":
        _require(
            document["error_message"] == "Pi reached max_turns" and calls[invocation] == turns,
            "Expected the initial AppWorld Pi holdout to exhaust its turn limit",
        )
    elif config["harness"] == "openclaw":
        _require(
            document["error_message"] == f"OpenClaw reached max_iterations={turns}"
            and calls[invocation] == turns,
            "Expected the selected AppWorld OpenClaw holdout to exhaust its turn limit",
        )
    else:
        _require(
            document["error_message"].startswith("API Error: Connection dropped (ECONNRESET)")
            and "BlockingIOError: [Errno 11]" in process["stderr"]
            and "sock.connect('/model.sock')" in process["stderr"],
            "Expected the selected AppWorld Claude Code holdout to encounter the local relay backlog",
        )


def reconcile_appworld_audit(run):
    """Bind an already completed holdout to its archived AppWorld verifier."""
    run = Path(run).resolve()
    config = _read(run / "manifest.json")
    state = _read(run / "status.json")
    (audit,) = config["audits"]
    harness = config["harness"]
    _require(
        config["source"]["name"] == audit["benchmark"]["name"] == "appworld"
        and harness in ("pi", "openclaw", "claude_code")
        and config["model"] == "deepseek-flash"
        and config["runs_formal_eval"] is False
        and state["status"] == "failed",
        "Expected a selected AppWorld development run with an interrupted holdout",
    )
    name = audit["name"]
    trust = run / "trust"
    archive = trust / f"{name}-initial.json"
    selection = _read(trust / "selection.json")["snapshots"]
    initial = selection["initial"]["id"]
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    transport, endpoint = ("messages", "https://api.deepseek.com/anthropic/v1/messages") if harness == "claude_code" else ("chat", _CHAT)
    events = Counter(call.rsplit("-", 1)[0] for call, *_ in settled(run, transport, endpoint))
    index = {
        "schema": "trustrsi.reconciled-executions.v1",
        "reconciler": "appworld",
        "source": str(run),
        "manifest_sha256": digest(run / "manifest.json"),
        "audits": {},
        "model_calls": 0,
    }
    audit_files = list(trust.glob(f"{name}-*.json"))
    if harness == "pi":
        _require(state["error"].endswith("Pi reached max_turns"), "Unexpected Pi audit interruption")
        if not audit_files:
            first = run / "invocations" / f"{name}-initial-000001"
            _require(
                list(first.parent.glob(f"{name}-*")) == [first],
                "Expected only the initial holdout attempt without a grade",
            )
            _verify_interrupted_holdout(run, config, task, initial, events, arm="initial")
            return index
        _verify_resumed_pi_source(run, config)
    _require(
        audit_files == [archive],
        "Expected a single completed AppWorld holdout arm",
    )
    (row,) = _read(archive)
    invocation = f"{name}-initial-000001"
    if harness != "pi":
        _verify_interrupted_holdout(run, config, task, selection["selected"]["id"], events)
    _, files = _witnessed_episode(
        benchmark,
        task,
        row,
        run / "invocations" / invocation,
        initial,
        config["target"]["max_turns"],
        events[invocation],
    )
    index["audits"][name] = {
        "task_ids": [task.task_id],
        "executions": [
            {
                "role": "initial",
                "repetition": 1,
                "snapshot_id": initial,
                "evidence": archive.name,
                "sha256": digest(archive),
                "reused": False,
                "witnesses": [
                    {"file": str(path.relative_to(run)), "sha256": digest(path)}
                    for path in files
                ],
            }
        ],
    }
    return index


def reconcile_appworld_frozen(run, target_turns):
    """Regrade the completed arms before rerunning only the incomplete frozen control."""
    run = Path(run).resolve()
    manifest_path = run / "manifest.json"
    manifest = _read(manifest_path)
    (audit,) = manifest["audits"]
    name = audit["name"]
    turns = manifest["target"]["max_turns"]
    state = _read(run / "status.json")
    _require(
        type(target_turns) is int and turns < target_turns <= 96
        and (manifest["source"]["name"], manifest["algorithm"]["name"], manifest["harness"])
        == ("appworld", "darwinx", "openclaw")
        and manifest["model"] == "deepseek-flash" and manifest["scope"] == "development_only"
        and not manifest["formal_data_used"] and not manifest["runs_formal_eval"] and not manifest.get("resume_from")
        and audit["benchmark"]["name"] == "appworld" and state["status"] == "failed"
        and state["error"] == f"Native trajectory failed: OpenClaw reached max_iterations={turns}",
        "Expected the sealed DarwinX OpenClaw AppWorld control interruption",
    )
    task, selection, counts, entries = completed_appworld_holdout_arms(run, manifest, audit)
    _verify_interrupted_holdout(run, manifest, task, selection["initial"]["id"], counts, arm="frozen")
    invocation = f"{name}-frozen-000001"
    prefix = [row for row in settled(run, "chat", _CHAT) if row[0].startswith(invocation + "-")]
    _require(
        [row[0] for row in prefix] == [f"{invocation}-{i:04d}" for i in range(1, turns + 1)],
        "The incomplete control must retain its complete original provider prefix",
    )
    pending = run / "invocations" / invocation
    return {
        "schema": "trustrsi.reconciled-executions.v1", "reconciler": "appworld-openclaw-frozen",
        "source": str(run), "manifest_sha256": digest(manifest_path), "model_calls": 0,
        "incomplete_role": "frozen", "new_target_turn_cap": target_turns,
        "prior_control_replies": [{"call_id": row[0], "sha256": row[5]} for row in prefix],
        "audits": {name: {"task_ids": [task.task_id], "executions": entries}},
        "pending_witnesses": [{"file": str(file.relative_to(run)), "sha256": digest(file)}
                              for file in (pending / "input.json", pending / "process.json", pending / "result.json")],
    }


def completed_appworld_holdout_arms(run, manifest, audit):
    """Check the two complete grades without constructing a new frozen control."""
    name = audit["name"]
    turns = manifest["target"]["max_turns"]
    benchmark = create_benchmark(audit["benchmark"])
    (task,) = benchmark.load()["test"]
    _require(manifest["input_membership"][name] == [task.task_id]
             and task.task_id not in {key for ids in manifest["input_membership"]["source"].values() for key in ids},
             "AppWorld holdout must stay separate from the original source tasks")
    trust = run / "trust"
    selection = _read(trust / "selection.json")["snapshots"]
    rows = tuple(settled(run, "chat", _CHAT))
    counts = Counter(call.rsplit("-", 1)[0] for call, *_ in rows)
    expected = {f"{name}-{role}.json" for role in ("initial", "selected")}
    _require(expected == {path.name for path in trust.glob(f"{name}-*.json")},
             "Exactly the original initial and selected AppWorld grades must be present")
    entries = []
    for role in ("initial", "selected"):
        snapshot = selection[role]["id"]
        path = trust / f"{name}-{role}.json"
        (row,) = _read(path)
        folder = run / "invocations" / (path.stem + "-000001")
        _, files = _witnessed_episode(benchmark, task, row, folder, snapshot, turns, counts[folder.name])
        entries.append({"role": role, "repetition": 1, "snapshot_id": snapshot, "evidence": path.name,
                        "sha256": digest(path), "reused": False,
                        "witnesses": [{"file": str(file.relative_to(run)), "sha256": digest(file)} for file in files]})
    return task, selection, counts, entries
