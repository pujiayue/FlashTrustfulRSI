"""Resume the failed editor of a sealed public research development run."""

from base64 import b64decode
from collections import Counter, deque
from hashlib import sha256
import json
from pathlib import Path
import re

from trustrsi.deepseek_debug import ledger_status
from trustrsi.evidence.invocation_prefix import InvocationPrefix
from trustrsi.evidence.provenance import digest
from trustrsi.evidence.provider_receipts import settled, verified_invalid_chat_reply
from trustrsi.integrations.flashrsi import create_benchmark
from trustrsi.provider import write_json

from .web_research_receipts import bind_web_episode_replay, replay_judge, verify_web_episode


_ENDPOINT = "https://api.deepseek.com/chat/completions"


def _read(path):
    return json.loads(path.read_bytes())


def _source_trajectories(run):
    return [(trace, row) for trace in sorted((run / "trust/native/trajectories").glob("*.json"))
            for row in _read(trace).get("trajectories", ())]


def _episode_number(receipt):
    return int(receipt[0].removeprefix("deepsearchqa-").split("-", 1)[0])


def _witness_added_files(run, editor, rejection):
    folder = run / "invocations" / editor
    original = _read(folder / "input.json")["edit_inputs"]
    exported = _read(folder / "result.json")["document"]["edited_files"]
    added = exported.keys() - original.keys()
    parents = {Path(name).parent for name, entry in original.items() if entry["mode"] & 0o200}
    if not 0 < len(added) <= 2 or any(Path(name).parent not in parents or Path(name).is_absolute()
                                     or ".." in Path(name).parts for name in added):
        raise ValueError("Unexpected new files in the archived editor checkout")
    db = run / "provider-chat/deepseek-debug.sqlite3"
    record = verified_invalid_chat_reply(db, rejection)
    if record is None:
        raise ValueError("Missing verified interrupted editor receipt")
    completed = {item["tool_call_id"]: item["content"] for item in record[1]["messages"]
                 if item["role"] == "tool"}
    wanted = {name: b64decode(exported[name]["data"], validate=True) for name in added}
    writes = Counter()
    for ident, _, reply, *_ in settled(run, "chat", _ENDPOINT, witnessed_rejection=rejection):
        if ident.rsplit("-", 1)[0] != editor:
            continue
        for choice in reply["choices"]:
            for call in choice["message"].get("tool_calls") or ():
                tool = call["function"]
                if tool["name"] != "write_file":
                    continue
                args = json.loads(tool["arguments"])
                path = args["path"]
                if path in wanted and args["content"].encode() == wanted[path] and completed.get(call["id"]) == f"Wrote {path}":
                    writes[path] += 1
    if writes != Counter({name: 1 for name in wanted}):
        raise ValueError("An added editor file has no exact checkpoint write")
    return {name: sha256(data).hexdigest() for name, data in wanted.items()}


class ArchivedResearchSource:
    """Verify ordered source rollouts and their original independent judge calls."""

    def __init__(self, run, budget):
        self.run = run
        self.auxiliary = tuple(settled(run, "judge", _ENDPOINT))
        self.budget = budget
        self.ready = deque()
        self.confirmed = {}
        self.proofs = []
        self.trajectories = []
        self.extensions = {}
        self.editor_checkpoint_additions = {}

    async def prepare(self, source_spec, editor):
        self.ready, self.confirmed = await self._verify(
            self.run, source_spec, editor, self.auxiliary)

    async def _verify(self, run, source_spec, rejection, auxiliary):
        judge, judge_calls = replay_judge(sorted(auxiliary, key=_episode_number), self.budget["per_call_output"])
        calls = Counter(name.rsplit("-", 1)[0] for name, *_ in settled(
            run, "chat", _ENDPOINT, witnessed_rejection=rejection,
        ) if name.startswith("source-"))
        bench = create_benchmark(source_spec)
        tasks = {task.task_id: task for split, rows in bench.load().items()
                 if split in ("train", "dev") for task in rows}
        archives = _source_trajectories(run)
        rows = [row for _, row in archives]
        offset = len(self.trajectories)
        if rows[:offset] != self.trajectories:
            raise ValueError("Continued research changed the earlier native trajectories")
        invocations = sorted((run / "invocations").glob("source-*"))
        ready, confirmed = deque(), {}
        for index, (invocation, archive) in enumerate(zip(invocations, archives[offset:], strict=True), 1):
            count = calls.pop(invocation.name)
            result, proof = await verify_web_episode(
                run, bench, tasks, judge, index, invocation, archive, count, miniagent=True)
            ready.append(result)
            confirmed[invocation.name] = count
            self.proofs.append({**proof, "archive": str(run)})
        if calls or judge_calls or (not offset and not ready):
            raise ValueError("Unmatched original research source or judge receipts")
        self.trajectories = rows
        return ready, confirmed

    async def prepare_extension(self, source_spec, extension):
        if "preceding" in extension:
            await self.prepare_extension(source_spec, extension["preceding"])
        run = Path(extension["directory"]).resolve()
        if digest(run / "manifest.json") != extension["manifest_sha256"]:
            raise ValueError("Intermediate research manifest changed")
        editor = extension["terminal_editor"]
        rejected = [row for row in ledger_status(run / "provider-chat")["calls"] if row["state"] != "success"]
        rejection = None
        settled_stop = extension.get("normalize_prefaced_review") is True or extension.get("unbilled_research_editor_stop") is True
        if rejected or not settled_stop:
            row, = rejected
            if row["state"] != "invalid_response" or row["call_id"].rsplit("-", 1)[0] != editor:
                raise ValueError("Expected one witnessed intermediate research editor rejection")
            rejection = row["call_id"]
        if extension.get("verify_added_files") is True:
            self.editor_checkpoint_additions[editor] = _witness_added_files(run, editor, rejection)
        auxiliary = tuple(settled(run, "judge", _ENDPOINT))
        ready, confirmed = await self._verify(run, source_spec, rejection, auxiliary)
        self.extensions[run] = auxiliary, ready, confirmed

    def extend(self, run, recipe, calls, extension):
        auxiliary, ready, confirmed = self.extensions.pop(run)
        for name, count in confirmed.items():
            if calls.pop(name, ()) != ["success"] * count:
                raise ValueError("Intermediate research source request count changed")
        self.ready.extend(ready)
        return auxiliary

    def confirm_paid_invocation(self, invocation, process, count):
        if self.confirmed.pop(invocation.name) != count:
            raise ValueError("Original research source request count changed")


class ResearchEditorPrefix(InvocationPrefix):
    """Use the same native evolution after a witnessed editor output truncation."""

    @classmethod
    async def prepare(cls, binding, recipe, image, upstream):
        run = Path(binding["directory"]).resolve()
        old = _read(run / "manifest.json")
        editor = binding.get("editor_rejection", "")
        marker = {"ahe": "[AHE: evolve]", "modular_rsi": "[ModularRSI: edit]"}.get(old["algorithm"]["name"])
        if (set(binding) - {"extension"} != {"directory", "manifest_sha256", "research_editor_prefix", "editor_rejection"}
                or (old["source"]["name"], old["harness"]) != ("deepsearchqa", "miniagent")
                or not marker or not re.fullmatch(r"worker-[0-9]{6}", editor)
                or not _read(run / "invocations" / editor / "input.json")["prompt"].startswith(marker)):
            raise ValueError("Expected a sealed DeepSearchQA editor interruption")
        rejected, = (call for call in ledger_status(run / "provider-chat")["calls"] if call["state"] != "success")
        if rejected["state"] != "invalid_response" or rejected["call_id"].rsplit("-", 1)[0] != editor:
            raise ValueError("Expected one local rejection on the named editor")
        archive = ArchivedResearchSource(run, old["budget"])
        await archive.prepare(old["source"], rejected["call_id"])
        if binding.get("extension"):
            await archive.prepare_extension(old["source"], binding["extension"])
        return cls(binding, recipe, image, upstream, archived_source=archive)

    def __init__(self, binding, recipe, image, upstream, *, archived_source):
        previous = archived_source.budget
        budget = recipe["budget"]
        latest = binding.get("extension", {})
        research_stop = latest.get("unbilled_research_editor_stop") is True
        previous_limit = latest["previous_request_limit"] if research_stop else previous["requests"]
        added = budget["requests"] - previous_limit
        if budget != previous and (
            {**previous, "requests": budget["requests"]} != budget or not 0 < added <= 120
            or recipe["algorithm"]["name"] != "modular_rsi"
            or not (research_stop or latest.get("withhold_full_file_write"))
        ):
            raise ValueError("Only a bounded request continuation is supported for the sealed research editor")
        super().__init__(binding, {**recipe, "budget": previous}, image, upstream, archived_source=archived_source)
        self.archived = archived_source
        if self.tails:
            editor, = self.tails.values()
            if not (editor.truncated or research_stop and editor.budget_stop):
                raise ValueError("Expected a truncated research editor")
            self.editor_receipt = editor.receipt
        else:
            extension = binding["extension"]
            last_editor = extension["preceding"]["terminal_editor"]
            self.editor_receipt = _read(self.history / "invocations" / last_editor / "continued-turn.json")
        self.request_extension = None
        if added:
            if not self.tails or (not research_stop and not 0 <= previous_limit - self.usage["requests"] <= 16):
                raise ValueError("Additional requests require a verified near-exhausted editor continuation")
            self.request_extension = {"original": previous_limit, "extended": budget["requests"],
                                      "replayed": self.usage["requests"]}
            self.compact_new_edits = True
        if self.archived.confirmed or self.archived.extensions:
            raise ValueError("The original editor interruption or source archive did not match")

    def worker_transport(self, provider):
        return provider

    def bind(self, runtime):
        return bind_web_episode_replay(self.archived.ready, runtime)

    def verify_history(self, directory):
        if self.archived.ready:
            raise ValueError("An original research source trajectory was not consumed")
        super().verify_history(directory)
        write_json(directory / "continued-web-editor.json", {
            "source": str(self.source), "source_episodes": self.archived.proofs,
            "editor": self.editor_receipt, "model_calls_in_replay": 0,
            **({"request_extension": self.request_extension} if self.request_extension else {}),
        })
