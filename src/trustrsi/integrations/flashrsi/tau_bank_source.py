"""Resume native Banking evolution from fully witnessed source episodes."""

from collections import Counter, deque
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.final_answer import ModularFindingFinalAnswer
from trustrsi.evidence.invocation_prefix import InvocationPrefix, settled_spend
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, text_worker_transport, verified_http_interruption
from trustrsi.integrations.flashrsi import create_benchmark, native_adapter
from trustrsi.provider import write_json

from .runtime.responses import DeepSeekResponsesProvider, validate_response
from .tau_receipts import snapshot_turn, verify_rejected_snapshot_turn

_CHAT = "https://api.deepseek.com/chat/completions"
_ROLES = ("chat", "judge", "simulator")


def _read(path):
    return json.loads(path.read_bytes())


def _require(condition, message):
    if not condition:
        raise ValueError(message)


class BankingSourcePrefix:
    legacy_modular_contract = False
    replaying_original = False

    def __init__(self, binding, recipe, image, upstream, *, ancestors=frozenset()):
        self.source = source = Path(binding["directory"]).resolve()
        _require(source not in ancestors, "Cyclic Banking source continuation")
        manifest = source / "manifest.json"
        old = _read(manifest)
        codex_repair = binding.get("banking_rejected_codex_tool_tail") is True
        first_tool = binding.get("banking_rejected_first_tool_tail") is True
        first_balance = binding.get("banking_first_balance_tail") is True
        first_episode = first_tool or first_balance
        profile = old["algorithm"]["name"], old["harness"]
        gepa_openclaw = profile == ("gepa", "openclaw")
        if codex_repair and (
            set(binding) != {"directory", "manifest_sha256", "banking_source_prefix", "banking_rejected_codex_tool_tail"}
            or profile != ("ace", "codex") or old.get("invocation_prefix")
            or old["scope"] != "development_only" or old["formal_data_used"]
        ):
            raise ValueError("Expected the sealed ACE Codex Banking tool rejection")
        if first_episode:
            field = "banking_first_balance_tail" if first_balance else "banking_rejected_first_tool_tail"
            supported = {("modular_rsi", "hermes")} if first_balance else {("adas", "pi"), ("adas", "hermes")}
            _require(
                set(binding) == {"directory", "manifest_sha256", "banking_source_prefix", field}
                and profile in supported and not old.get("invocation_prefix")
                and old["scope"] == "development_only" and not old["formal_data_used"]
                and not any(source.glob("invocations/worker-*")),
                "Expected the sealed first Banking episode before any editor using a supported profile",
            )
        self.target_route = ("responses", DeepSeekResponsesProvider.endpoint) if codex_repair else ("chat", _CHAT)
        self.replay_worker_invocations = not first_episode
        _require(
            digest(manifest) == binding["manifest_sha256"]
            and old["image"] == image
            and old["upstream_commit"] == upstream
            and old["model"] == "deepseek-flash"
            and old["runs_formal_eval"] is False
            and old["source"]["name"] == "tau3_banking"
            and old["worker"]["type"] == ("miniagent" if first_episode else "llm")
            and (first_episode or codex_repair or gepa_openclaw or profile in {
                ("ace", "openclaw"), ("opro", "opencode"), ("opro", "hermes"), ("gepa", "pi"),
                ("evoprompt", "hermes"), ("evoprompt", "opencode"),
            })
            and not (source / "trust/selection.json").exists()
            and _read(source / "status.json")["status"] == "failed",
            "Expected Banking source evolution interrupted before native selection",
        )
        for key, value in recipe.items():
            if key != "invocation_prefix":
                _require(old.get(key) == value, f"Banking continuation changed {key}")
        self.prior = None
        if previous := old.get("invocation_prefix"):
            _require(
                previous.get("banking_source_prefix") is True
                and (old["algorithm"]["name"] == "evoprompt" or gepa_openclaw),
                "Expected a previous sealed Banking continuation",
            )
            parent = Path(previous["directory"]).resolve()
            parent_recipe = _read(parent / "manifest.json")
            for key in ("source", "audits", "algorithm", "harness", "model", "budget",
                        "target", "worker", "data_sha256", "environments", "audit_schedule"):
                _require(old.get(key) == parent_recipe.get(key), f"Banking recipe differs at {key}")
            self.prior = BankingSourcePrefix(
                previous, parent_recipe, image, upstream, ancestors=ancestors | {source}
            )
        env = source / "environment-tau3-banking"
        receipts = sorted(env.glob("*.json"))
        *complete, interrupted = receipts
        failure = _read(interrupted)
        _require(
            (not complete if first_episode else bool(complete))
            and [p.name for p in receipts]
            == [f"{i:06d}.json" for i in range(1, len(receipts) + 1)]
            and failure["status"] == "failed"
            and not failure["timeout"]
            and not failure["child_exit"],
            "Expected complete Banking episodes followed by one native target rejection",
        )
        target_role, _ = self.target_route
        ledgers = {role: ledger_status(source / f"provider-{role}") for role in {*_ROLES, target_role}}
        unindexed = binding.get("banking_recover_completed_episode") is True
        repair_tail = binding.get('banking_rejected_tool_tail') is True or unindexed or codex_repair or first_episode
        if unindexed:
            _require(
                set(binding) == {"directory", "manifest_sha256", "banking_source_prefix", "banking_recover_completed_episode"}
                and self.prior is None and (old["algorithm"]["name"], old["harness"]) == ("opro", "hermes")
                and old["scope"] == "development_only" and old["formal_data_used"] is False
                and len(complete) == 3 and not failure["inference_failures"],
                "Expected the original OPRO Hermes candidate pair with one additional scored episode",
            )
        elif gepa_openclaw:
            _require(
                set(binding) == {"directory", "manifest_sha256", "banking_source_prefix", "banking_rejected_tool_tail"}
                and repair_tail and len(complete) == (6 if self.prior is None else 2)
                and old["scope"] == "development_only" and not old["formal_data_used"]
                and not failure["inference_failures"],
                "Expected the sealed GEPA Banking episodes preceding the rejected OpenClaw tool",
            )
        elif repair_tail and not (codex_repair or first_episode):
            _require(self.prior is not None and (old['algorithm']['name'], old['harness']) == ('evoprompt', 'hermes')
                     and failure['native_error'] == 'Tau Target turn failed (RuntimeError)'
                     and not failure['inference_failures'],
                     'A Banking target-tool retry requires the witnessed interrupted Hermes episode')
        if first_balance:
            rejected = self._provider_stop(ledgers, failure, int(interrupted.stem))
            _require(
                (rejected["role"], rejected["call_id"], rejected["http_status"]) == ("chat", "source-000002-0001", 402)
                and failure["role_calls"] == {"simulator": 2}
                and len(ledgers["chat"]["calls"]) == 2,
                "Expected a first balance rejection following one witnessed target and two simulator turns",
            )
        elif self.prior is None or repair_tail:
            _require(failure["native_error"] == "Tau Target turn failed (RuntimeError)",
                     "Expected the native target rejection in the first Banking run")
            receipt = self._rejection(failure)
            identifier, state, *_ = receipt
            if first_tool and profile == ("adas", "hermes"):
                reply = json.loads(receipt[4])
                proposed = [call["function"]["name"] for call in reply["choices"][0]["message"]["tool_calls"]]
                _require(
                    identifier == "source-000015-0001" and proposed == ["grep"]
                    and failure["role_calls"] == {"simulator": 5},
                    "Expected the witnessed first ADAS Hermes Banking rejection after fourteen target turns",
                )
            if gepa_openclaw:
                reply = json.loads(receipt[4])
                tools = [call["function"]["name"] for call in reply["choices"][0]["message"]["tool_calls"]]
                original = ("source-000111-0001", ["grep"])
                continuation = ("source-000031-0001", ["unlock_discoverable_agent_tool"])
                _require((identifier, tools) == (original if self.prior is None else continuation),
                         "Expected the original undeclared GEPA Banking tool")
            rejected = {"role": target_role, "call_id": identifier, "state": state}
        else:
            rejected = self._provider_stop(ledgers, failure, int(interrupted.stem))
        self.episodes = deque(self.prior.episodes if self.prior else ())
        retained = self.prior.proof if self.prior else []
        indexed = complete[:-1] if unindexed else complete
        current = self._recover_episodes(old, indexed, rejected, failure, all_completed=complete)
        self.proof = [*retained, *current]
        self.tail = None
        self.unindexed = None
        first = 1 + sum(item.get('native_target_turns', item['target_turns']) for item in current)
        if unindexed:
            from .tau_bank_tail import BankingClosedEpisode

            path = complete[-1]
            receipt = _read(path)
            _require(first == 33 and identifier == "source-000059-0001"
                     and receipt["snapshot_id"] == failure["snapshot_id"]
                     and receipt["snapshot_id"] != current[0]["snapshot_id"],
                     "Banking candidate episode boundaries do not match the original trace")
            self.unindexed = BankingClosedEpisode(source, receipt, int(path.stem), first, 49, identifier)
            first = 49
        if repair_tail:
            from .tau_bank_tail import BankingRejectedToolTail

            self.tail = BankingRejectedToolTail(source, failure, int(interrupted.stem), first, rejected,
                                                target_route=self.target_route,
                                                **({"retry_note": ""} if first_balance else {}))
        ledgers = list(ledgers.values())
        self.usage = {
            "requests": sum(len(ledger["calls"]) for ledger in ledgers),
            "input_tokens": sum(ledger["accounted_input"] for ledger in ledgers),
            "output_tokens": sum(ledger["accounted_output"] for ledger in ledgers),
        }
        self.spent = settled_spend(source, self.usage["requests"])
        if self.prior:
            self.usage = {key: value + self.prior.usage[key] for key, value in self.usage.items()}
            self.spent += self.prior.spent
        self.rejected = {**rejected, "episode_sha256": digest(interrupted)}
        self.used = []

    def _provider_stop(self, ledgers, failure, sequence):
        (entry,) = (
            (role, item["call_id"], item["state"])
            for role, ledger in ledgers.items() for item in ledger["calls"]
            if item["state"] != "success"
        )
        role, identifier, state = entry
        _require(
            state == "http_error" and role in ("chat", "simulator")
            and ledgers[role]["endpoint"] == _CHAT and ledgers[role]["model"] == "deepseek-flash",
            "Expected a settled official provider interruption",
        )
        database = self.source / f"provider-{role}/deepseek-debug.sqlite3"
        interruption = verified_http_interruption(database, identifier, _CHAT)
        if role == "chat":
            match = re.fullmatch(r"(source-[0-9]{6})-([0-9]{4})", identifier)
            _require(
                match and match[1] == max(p.name for p in (self.source / "invocations").glob("source-*"))
                and failure["native_error"] == "Tau Target turn failed (RuntimeError)"
                and not failure["inference_failures"],
                "The provider error did not interrupt the last Banking target turn",
            )
            number = int(match[2])
            _, process, document = snapshot_turn(
                self.source, match[1], failure["snapshot_id"],
                expected_errors=({"error_type": "TransportError", "calls": number},),
            )
            _require(
                document["status"] == "error" and process["inference_calls"] == number,
                "The interrupted target has conflicting terminal evidence",
            )
        else:
            next_call = failure["role_calls"]["simulator"] + 1
            _require(
                identifier == f"tau2-{sequence}-simulator-{next_call}"
                and failure["inference_failures"] == [{"role": "simulator", "error_type": "TransportError"}],
                "The provider error did not interrupt the recorded simulator episode",
            )
        return {"role": role, "call_id": identifier, "state": state, **interruption}

    def _rejection(self, failure):
        target_role, endpoint = self.target_route
        path = self.source / f"provider-{target_role}/deepseek-debug.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            (receipt,) = db.execute(
                "SELECT call_id,status,error,request,response,request_hash FROM calls WHERE status!='success'"
            ).fetchall()
        call = receipt[0]
        match = re.fullmatch(r"(source-[0-9]{6})-([0-9]{4})", call)
        _require(
            match, "The rejected Banking request does not belong to source evolution"
        )
        invocation, number = match[1], int(match[2])
        _, process, document = snapshot_turn(
            self.source,
            invocation,
            failure["snapshot_id"],
            expected_errors=({"error_type": "TransportError", "calls": number},),
        )
        last = max(p.name for p in (self.source / "invocations").glob("source-*"))
        _require(
            invocation == last, "The original source continued after the rejection"
        )
        if target_role == "chat":
            verify_rejected_snapshot_turn(receipt, process, document, number)
        else:
            _, state, error, raw_request, raw_reply, checksum = receipt
            request, reply = json.loads(raw_request), json.loads(raw_reply)
            validate_response(reply)
            declared = {item["name"] for tool in request["tools"] for item in tool.get("tools", [tool])}
            proposed = {item["name"] for item in reply["output"]
                        if item["type"] in {"function_call", "custom_tool_call"}}
            _require(
                state == "invalid_response" and number == process["inference_calls"] == 1
                and error == "ValueError: Returned tool was not declared by native Codex"
                and document["status"] == "error" and request["model"] == "deepseek-flash"
                and sha256((endpoint + "\0" + raw_request).encode()).hexdigest() == checksum
                and proposed - declared == {"grep"} and "exec_command" in declared
                and not failure["inference_failures"],
                "Expected the witnessed undeclared grep call in the native Codex episode",
            )
        return receipt

    def _recover_episodes(self, old, receipt_paths, rejected, failure, *, all_completed):
        source = self.source
        def provider_rows(role):
            witness = ({"witnessed_rejection": rejected["call_id"], "rejected_state": rejected["state"]}
                       if rejected and role == rejected["role"] else {})
            endpoint = self.target_route[1] if role == self.target_route[0] else _CHAT
            return tuple(settled(source, role, endpoint, **witness))

        requests = provider_rows("chat")
        self.worker_rows = {
            call: (request, reply)
            for call, request, reply, *_ in requests
            if call.startswith("text-worker-")
        }
        self.worker_calls = frozenset(self.worker_rows)
        target_requests = requests if self.target_route[0] == "chat" else provider_rows(self.target_route[0])
        target = {call for call, *_ in target_requests if call.startswith("source-")}
        agent_workers = {call for call, *_ in requests if call.startswith("worker-")}
        _require(
            len(requests) + (len(target_requests) if self.target_route[0] != "chat" else 0)
            == len(target) + len(self.worker_rows) + len(agent_workers)
            and (not agent_workers or (
                failure is None and old["worker"]["type"] == "miniagent" and not self.worker_rows
            )),
            "Unexpected Banking role requests",
        )
        roles = {role: provider_rows(role) for role in ("simulator", "judge")}
        native = source / "trust/native/trajectories"
        entries = [
            (path, row)
            for path in sorted(native.glob("*.json"))
            for row in _read(path).get("trajectories", ())
        ]
        self.native_rows = [row for _, row in entries]
        if self.prior:
            n = len(self.prior.native_rows)
            _require(self.native_rows[:n] == self.prior.native_rows,
                     "Banking continuation rewrote previously verified source trajectories")
            entries = entries[n:]
        _require(
            len(entries) == len(receipt_paths),
            "Some Banking episodes lack a native scored trajectory",
        )
        raw_workers = [path for path in sorted(native.glob("*-worker.json"))]
        self.native_workers = [_read(path) for path in raw_workers]
        workers = self.native_workers
        if self.prior:
            n = len(self.prior.native_workers)
            _require(workers[:n] == self.prior.native_workers,
                     "Banking continuation rewrote previously verified worker replies")
            workers = workers[n:]
        _require(
            len(workers) == (len({name.rsplit("-", 1)[0] for name in agent_workers})
                             if agent_workers else len(self.worker_rows)),
            "Some native Banking worker replies are missing",
        )
        for (request, response), raw in zip(self.worker_rows.values(), workers, strict=not agent_workers):
            _require(
                request["messages"][-1]["content"] == raw["prompt"]
                and response["choices"][0]["message"]["content"]
                == raw["trajectory"]["output"],
                "Native worker output differs from its sealed official reply",
            )
        if self.prior:
            _require(self.prior.worker_calls.isdisjoint(self.worker_calls),
                     "Duplicate official worker receipts between Banking continuations")
            self.worker_rows = {**self.prior.worker_rows, **self.worker_rows}
            self.worker_calls = frozenset(self.worker_rows)
        splits = create_benchmark(old["source"]).load()
        tasks = {
            task.task_id: task for split in ("train", "dev") for task in splits[split]
        }
        proof = []
        turn_number = 0
        all_episodes = [_read(path) for path in all_completed]
        if failure is not None:
            all_episodes.append(failure)
        inherited_simulator = ()
        inherited_target = ()
        if self.prior and (old["algorithm"]["name"] == "gepa" or failure is None):
            # The first episode in the continuation used simulator replies from its earlier run.
            before, current = self.prior.tail.receipt, all_episodes[0]
            inherited_simulator = tuple(self.prior.tail.simulator_rows)
            inherited_target = tuple(self.prior.tail.turns)
            _require(
                inherited_simulator and all(before[key] == current[key] for key in
                                            ("task_id", "task_checksum", "scenario_sha256", "snapshot_id"))
                and len(inherited_simulator) <= current["role_calls"]["simulator"]
                and (failure is None or len(inherited_simulator) == current["role_calls"]["simulator"]),
                "The resumed Banking episode differs from its inherited simulator receipts",
            )
        for role, records in roles.items():
            expected = {
                f"tau2-{seq}-{role}-{index}"
                for seq, record in enumerate(all_episodes, 1)
                for index in range(1, record["role_calls"].get(role, 0) + 1)
            }
            if role == "simulator":
                expected.difference_update(f"tau2-1-simulator-{i}" for i in range(1, len(inherited_simulator) + 1))
            _require(
                {row[0] for row in records} == expected,
                f"Banking {role} ledger differs",
            )
        for path, (trajectory_path, row), episode in zip(
            receipt_paths, entries, all_episodes[:len(receipt_paths)], strict=True
        ):
            witness = [path, trajectory_path]
            event = row["messages"][-1]
            task = tasks[episode["task_id"]]
            _require(
                episode["status"] == "completed"
                and not episode["timeout"]
                and not episode["child_exit"]
                and not episode["inference_failures"]
                and row["status"] == "finished"
                and event["type"] == "Tau2Simulator"
                and all(episode.get(key) == value for key, value in event.items())
                and event["task_checksum"] == task.metadata["task_checksum"]
                and event["task_id"] == task.task_id == row["task"]["task_id"]
                and event["reward"] == row["metrics"]["reward"],
                "Sealed Banking episode does not match the native score",
            )
            turns = [
                message["trajectory"]
                for message in row["messages"]
                if message["type"] == "Tau2AgentExecution"
            ]
            _require(turns, "Missing target turns in the scored Banking trajectory")
            prior_turns = () if proof else inherited_target
            _require(len(turns) >= len(prior_turns), "A resumed Banking episode lost an inherited target turn")
            for turn, (_, document) in zip(turns, prior_turns):
                _require(
                    all(turn[key] == document[key] for key in ("status", "messages", "task", "output", "metrics")),
                    "Inherited Banking target differs from the earlier native receipt",
                )
            for turn in turns[len(prior_turns):]:
                turn_number += 1
                name = f"source-{turn_number:06d}"
                files, process, document = snapshot_turn(
                    source, name, event["snapshot_id"]
                )
                _require(
                    turn["status"] == document["status"] == "finished"
                    and turn["messages"][0]["snapshot_id"] == event["snapshot_id"]
                    and turn["messages"][1:] == document["messages"]
                    and all(
                        turn[key] == document[key]
                        for key in ("task", "output", "metrics")
                    ),
                    "Saved Banking target turn differs from its native result",
                )
                for i in range(1, process["inference_calls"] + 1):
                    target.remove(f"{name}-{i:04d}")
                witness.extend(files)
            trajectory = native_adapter.records.decode(
                {key: value for key, value in row.items() if key != "task"},
                task=task,
            )
            self.episodes.append((event["snapshot_id"], task, trajectory))
            proof.append(
                {
                    "source_run": str(source),
                    "task_id": task.task_id,
                    "snapshot_id": event["snapshot_id"],
                    "native_reward": event["reward"],
                    "target_turns": len(turns),
                    "witnesses": {
                        str(path.relative_to(source)): digest(path) for path in witness
                    },
                }
            )
            if len(proof) == 1 and inherited_simulator:
                proof[-1]["inherited_simulator_requests"] = [
                    {"call_id": row[0], "request_sha256": row[-1]} for row in inherited_simulator
                ]
                proof[-1]["inherited_target_requests"] = self.prior.tail.proof["target"]
                proof[-1]["native_target_turns"] = len(turns) - len(prior_turns)
        _require(
            (not target if failure is None else all(int(call.split("-")[1]) > turn_number for call in target)),
            "Unmatched successful request inside a retained Banking episode",
        )
        return proof

    def remaining_budget(self, budget):
        return replace(
            budget,
            **{key: getattr(budget, key) - value for key, value in self.usage.items()},
        )

    def worker_transport(self, provider):
        return text_worker_transport(provider, self.worker_rows, self.worker_calls)

    def bind(self, runtime):
        async def run(agent, task):
            if not self.episodes:
                if self.unindexed is not None and not self.unindexed.used:
                    return await self.unindexed.run(runtime, agent, task)
                if self.tail is not None and not self.tail.used:
                    return await self.tail.run(runtime, agent, task)
                return await runtime(agent, task)
            snapshot, expected, trajectory = self.episodes.popleft()
            _require(
                agent.snapshot.id == snapshot and task == expected,
                "Native Banking execution diverged before the last sealed episode",
            )
            self.used.append(task.task_id)
            return trajectory

        return run

    def verify_history(self, directory):
        _require(
            not self.episodes and not self.worker_rows and (self.tail is None or self.tail.used)
            and (self.unindexed is None or self.unindexed.used),
            "Unused sealed Banking episodes or worker replies",
        )
        write_json(
            directory / "continued-prefix.json",
            {
                "source": str(self.source),
                "retained_task_ids": self.used,
                "episodes": self.proof,
                "replaced_failure": self.rejected,
                "source_lineage": self._source_lineage(),
                "retained_worker_requests": len(self.worker_calls),
                "new_model_calls_in_replay": 0,
                **({"reconstructed_candidate_episode": self.unindexed.proof} if self.unindexed is not None else {}),
                **({'partially_reused_episode': self.tail.proof} if self.tail is not None else {}),
            },
        )

    def _source_lineage(self):
        current = {"source": str(self.source), "interrupted": self.rejected}
        if self.prior:
            return [*self.prior._source_lineage(), current]
        return [current]


class _PrefacedBankingFinding(ModularFindingFinalAnswer):
    @staticmethod
    def revision(answer, prompt, reason):
        from .workers import unique_json_suffix

        suffix = unique_json_suffix(answer, list)
        _require(suffix != answer, "Expected one prefaced Banking finding")
        return ModularFindingFinalAnswer.revision(suffix, prompt, reason)


class _CompletedBankingContrasts(BankingSourcePrefix):
    def __init__(self, source, old, *, contrast_count, prior=None):
        self.source = source
        self.prior = prior
        self.target_route = ("chat", _CHAT)
        self.episodes, self.used = deque(), []
        self.unindexed = self.tail = None
        receipts = sorted((source / "environment-tau3-banking").glob("*.json"))
        _require([p.name for p in receipts] == [f"{i:06d}.json" for i in range(1, contrast_count + 1)],
                 "Expected the sealed Banking contrasts")
        self.proof = self._recover_episodes(old, receipts, None, None, all_completed=receipts)
        self.auxiliary = tuple(row for role in ("simulator", "judge") for row in settled(source, role, _CHAT))
        self.counts = Counter(name.rsplit("-", 1)[0] for name, *_ in settled(source, "chat", _CHAT)
                              if name.startswith("source-"))

    def confirm_paid_invocation(self, folder, process, count):
        _require(count == self.counts.pop(folder.name, None) == process["inference_calls"] > 0
                 and process["returncode"] == 0 and not process.get("wire_errors"),
                 "Sealed Banking source invocation has unmatched provider calls")


class _BankingContrastArchive(_CompletedBankingContrasts):
    """Verify complete scored contrasts and preserve the previous simulator lineage."""

    def __init__(self, source, old, image, upstream):
        self.verified_parent = parent = old["invocation_prefix"]
        _require(parent.get("banking_first_balance_tail") is True,
                 "Expected Banking contrasts with their witnessed first episode continuation")
        original = _read(Path(parent["directory"]) / "manifest.json")
        fields = ("algorithm", "harness", "worker", "target", "source", "audits", "data_sha256",
                  "environments", "budget", "audit_schedule", "evaluators")
        _require(all(original.get(key) == old.get(key) for key in fields),
                 "The Banking continuation changed the original development configuration")
        prior = BankingSourcePrefix(parent, original, image, upstream, ancestors={source})
        super().__init__(source, old, contrast_count=4, prior=prior)


class BankingWorkerReplyContinuation(InvocationPrefix):
    """Replay scored contrasts and preserve the decision data in a sealed worker reply."""

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding["directory"]).resolve()
        old = _read(source / "manifest.json")
        harness = old["harness"]
        profiles = {
            "openclaw": ("banking_review_continuation", "terminal_json_review", 3),
            "opencode": ("banking_review_continuation", "terminal_json_review", 3),
            "pi": ("banking_worker_format_continuation", "modular_analysis_envelope", 1),
        }
        _require(harness in profiles, "Unsupported sealed Banking worker reply format")
        tag, rule, worker_count = profiles[harness]
        worker_reply = {"invocation": f"worker-{worker_count:06d}", "rule": rule}
        _require(set(binding) == {"directory", "manifest_sha256", tag, "worker_reply_repair"}
                 and binding[tag] is True
                 and digest(source / "manifest.json") == binding["manifest_sha256"]
                 and old["scope"] == "development_only" and old["formal_data_used"] is False
                 and (old["source"]["name"], old["algorithm"]["name"], old["worker"]["type"])
                 == ("tau3_banking", "modular_rsi", "miniagent")
                 and not old.get("invocation_prefix") and binding["worker_reply_repair"] == worker_reply,
                 "Expected a sealed Banking worker reply interrupted by JSON formatting")
        self.archive = _CompletedBankingContrasts(source, old, contrast_count=2)
        self.archive.worker_reply_rule = rule
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive)
        _require(not self.archive.counts and self.original_names == {f"worker-{i:06d}" for i in range(1, worker_count + 1)},
                 "Some recorded Banking source or worker commands were not accounted")

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def worker_transport(self, provider):
        return provider

    def verify_history(self, directory):
        _require(not self.archive.episodes, "Not all sealed Banking contrasts were used")
        super().verify_history(directory)
        write_json(directory / "continued-banking-worker-reply.json", {
            "source": str(self.source), "episodes": self.archive.proof, "model_calls_in_replay": 0,
        })


class BankingAnalysisContinuation(InvocationPrefix):
    """Reuse the scored contrasts and ask only for the rejected analysis field."""

    def __init__(self, binding, recipe, image, upstream):
        source = Path(binding["directory"]).resolve()
        old = _read(source / "manifest.json")
        _require(set(binding) == {"directory", "manifest_sha256", "banking_analysis_continuation"}
                 and digest(source / "manifest.json") == binding["manifest_sha256"]
                 and old["scope"] == "development_only" and old["formal_data_used"] is False
                 and (old["source"]["name"], old["algorithm"]["name"], old["harness"], old["worker"]["type"])
                 == ("tau3_banking", "modular_rsi", "hermes", "miniagent"),
                 "Expected the original development Banking ModularRSI analysis")
        name = "worker-000003"
        revision = _PrefacedBankingFinding(source, name, _read(source / "status.json")["error"])
        self.archive = _BankingContrastArchive(source, old, image, upstream)
        super().__init__(binding, recipe, image, upstream, archived_source=self.archive,
                         terminal_worker=(name, revision))
        _require(not self.archive.counts and self.original_names == {"worker-000001", "worker-000002", name},
                 "Some recorded Banking source or worker commands were not accounted")
        self.usage = {key: value + self.archive.prior.usage[key] for key, value in self.usage.items()}
        self.spent += self.archive.prior.spent
        self.legacy_modular_contract = False

    def bind(self, runtime):
        return self.archive.bind(runtime)

    def worker_transport(self, provider):
        return provider

    def verify_history(self, directory):
        _require(not self.archive.episodes, "Not all sealed Banking contrasts were used")
        super().verify_history(directory)
        write_json(directory / "continued-banking-analysis.json", {
            "original_source": str(self.archive.prior.source),
            "source": str(self.source), "episodes": self.archive.proof, "model_calls_in_replay": 0,
        })
