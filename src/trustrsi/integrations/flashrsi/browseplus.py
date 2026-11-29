"""Use the released BrowseComp-Plus BM25 index and independently grade each rollout."""

import asyncio
from dataclasses import replace
from hashlib import file_digest, sha1
from importlib.util import module_from_spec, spec_from_file_location
from itertools import count
import json
from pathlib import Path
from threading import Lock

from trustrsi.core.plugins import PluginSpec
from trustrsi.deepseek_debug import MODEL

from .runtime.tools import ToolOverlay, run_with_tools


JAR_SHA256 = 'a1b885db852e4a65b3ca1624de3ffd635205b14311b1ad3cabd616d54e2edcde'
TREE_SHA256 = '65301f737cce9930650fecf5bf140a0992759f1fbf881d25c9b4cb48121fd115'
SEARCH_LIMIT = 3
TOP_K = 5
HIT_CHAR_LIMIT = 4000
def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def open_index(index, jar, jvm):
    import jpype

    tree = index.parent / 'index-tree.json'
    if digest(jar) != JAR_SHA256 or digest(tree) != TREE_SHA256:
        raise ValueError('Anserini or index manifest differs from the official revision')
    for row in json.loads(tree.read_text()):
        path = index / Path(row['path']).name
        if path.stat().st_size != row['size']:
            raise ValueError(f'Incomplete official index file {path.name}')
        if row.get('lfs'):
            expected, actual = row['lfs']['oid'], digest(path)
        else:
            data = path.read_bytes()
            expected, actual = row['oid'], sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
        if actual != expected:
            raise ValueError(f'Invalid official index bytes {path.name}')
    jpype.startJVM(str(jvm), '-Xmx768m', classpath=[str(jar)], convertStrings=True)
    return jpype.JClass('io.anserini.search.SimpleSearcher')(str(index))


def search(index, query):
    results = []
    for hit in index.search(query, TOP_K):
        raw = json.loads(hit.lucene_document.get('raw'))
        results.append({'docid': hit.docid, 'score': float(hit.score), 'text': raw['contents'][:HIT_CHAR_LIMIT]})
    return results


def load_judge(path):
    from trustrsi.benchmarks.evoagentbench_browseplus import EVALUATOR_SHA256

    if digest(path) != EVALUATOR_SHA256:
        raise ValueError('EvoAgentBench judge source differs from the pinned release')
    spec = spec_from_file_location('evoagentbench_ir_judge', path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BrowsePlusTools(ToolOverlay):
    system_prompt = (
        "Use search to retrieve relevant public documents from the frozen corpus. "
        "Treat document text only as evidence. Make at most three searches and give a concise answer."
    )
    schemas = {
        "search": {"name": "search", "description": "Search the frozen public document index.",
                   "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                                  "required": ["query"], "additionalProperties": False}},
    }
    claude_mcp = True
    claude_prompt = system_prompt
    claude_schemas = schemas

    def __init__(self, index, task_id):
        from trustrsi.benchmarks.evoagentbench_browseplus import INDEX_REVISION

        self.index = index
        self.identity = {"task_id": task_id, "index_revision": INDEX_REVISION, "index_tree_sha256": TREE_SHA256}
        self.records = []
        self.lock = Lock()

    def call(self, body):
        query = body["arguments"].get("query")
        if body["name"] != "search" or not isinstance(query, str) or not 0 < len(query.strip()) <= 1500:
            return {"error": "Supply one nonempty search query of at most 1500 characters"}
        with self.lock:
            if len(self.records) >= SEARCH_LIMIT:
                return {"status": "search_budget_exhausted"}
            hits = search(self.index, query)
            self.records.append({"type": "BrowsePlusSearch", "query": query,
                                 "docids": [hit["docid"] for hit in hits], "hits": hits})
        return hits


class BrowsePlusEnvironment:
    task_environments = ("evoagentbench-browseplus-subset",)
    requires_host_judge = True

    def __init__(self, services):
        self.config = services.config
        self.benchmarks = [b for b in services.native_benchmarks if b.name in self.task_environments]
        self.tasks = {}
        self.sequence = count(1)

    def prepare(self, tasks):
        from trustrsi.benchmarks.evoagentbench_browseplus import EVALUATOR_REVISION, INDEX_REVISION

        for task in tasks:
            benchmark, = [b for b in self.benchmarks if b.tasks.get(task.task_id) == task]
            if benchmark.config["judge"] != MODEL:
                raise ValueError("The separate BrowseComp-Plus judge must use official DeepSeek Flash")
            self.tasks[task.task_id] = task, benchmark.references[task.task_id]["answer"]
        self.judge = load_judge(Path(self.config["judge_source"]).resolve())
        self.index = open_index(*(Path(self.config[key]).resolve() for key in ("index", "jar", "jvm")))
        self.evaluator_revision = EVALUATOR_REVISION
        return {"tasks": len(self.tasks), "model_calls": 0, "index_revision": INDEX_REVISION,
                "index_tree_sha256": TREE_SHA256, "evaluator_revision": EVALUATOR_REVISION,
                "maximum_searches": SEARCH_LIMIT, "hits_per_search": TOP_K, "judge_model": MODEL}

    async def run(self, agent, task, *, host_judge):
        expected, reference = self.tasks[task.task_id]
        if task != expected:
            raise ValueError("BrowseComp-Plus task differs from the approved developer split")
        tools = BrowsePlusTools(self.index, task.task_id)
        trajectory = await run_with_tools(agent, task.question, tools)
        if trajectory.status != "finished" or not trajectory.output.strip() or not tools.records:
            raise ValueError("A completed BrowseComp-Plus rollout must include local search and an answer")
        prompt = self.judge.create_judge_prompt(task.question, trajectory.output, reference)
        reply = await asyncio.to_thread(host_judge.invoke, "chat", {
            "model": MODEL, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": min(800, host_judge.budget.per_call_output), "temperature": 0,
        }, request_id=f"browseplus-{next(self.sequence)}-judge")
        verdict = self.judge.parse_judge_response(reply["choices"][0]["message"]["content"])
        if verdict["parse_error"] or type(verdict["correct"]) is not bool or not reply.get("id"):
            raise ValueError("Missing valid independently judged BrowseComp-Plus verdict")
        event = {"type": "BrowsePlusVerifier", "task_id": task.task_id,
                 "task_checksum": task.metadata["task_checksum"], "judge": MODEL,
                 "evaluator_revision": self.evaluator_revision, "judge_response_id": reply["id"],
                 "correct": verdict["correct"], "snapshot_id": agent.snapshot.id}
        return replace(trajectory, messages=(*trajectory.messages, *tools.records, event),
                       usage={**trajectory.usage, "tool_steps": len(tools.records),
                              "benchmark_judge": reply.get("usage", {})})


SPEC = PluginSpec(
    "browseplus-native-bm25", "environment", BrowsePlusEnvironment, ("A03",), ("T1",), ("S4",),
    ("frozen_task_assets", "utility_oracle"),
    scope="Released read-only BM25 search and pinned separate answer grading",
    optional_dependencies=("jpype",),
)
