"""Resume the remaining native editor turns after a rejected tool name."""

import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing
from trustrsi.evidence.provenance import digest
from trustrsi.provider import write_json

MARKER = "\nModule reference directories (do not edit): "


def reference_aliases(old_prompt, new_prompt):
    """Match native temporary reference directories by module, never by position alone."""
    old, sep, left = old_prompt.rpartition(MARKER)
    new, _, right = new_prompt.rpartition(MARKER)
    if not sep or old != new:
        return {}
    a, b = json.loads(left), json.loads(right)
    if a.keys() != b.keys():
        raise ValueError("Different branch references")
    aliases = {}
    for module, old_path in a.items():
        paths = old_path, b[module]
        for path in paths:
            if not re.fullmatch(
                r"modules-[a-z0-9_]+/" + re.escape(module) + r"/checkout-[a-z0-9_]+",
                path,
            ):
                raise ValueError("Unexpected native reference path")
        aliases[old_path] = paths[1]
        aliases[old_path.split("/")[0]] = paths[1].split("/")[0]
    return aliases


def relocate(text, aliases):
    if not aliases or not isinstance(text, str):
        return text
    pattern = "|".join(re.escape(k) for k in sorted(aliases, key=len, reverse=True))
    return re.sub(pattern, lambda m: aliases[m.group()], text)


class EditorTail:
    def __init__(self, run, name, original, document, calls, *, sealed_checkout=False):
        db = run / "provider-chat/deepseek-debug.sqlite3"
        with closing(
            sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        ) as conn:
            rows = conn.execute(
                "select call_id,status,request,response,error from calls where substr(call_id,1,?)=? order by call_id",
                (len(name) + 1, name + "-"),
            ).fetchall()
        last = rows[-1]
        if (
            not original["editing"]
            or len(rows) != len(calls)
            or any(r[1] != "success" for r in rows[:-1])
            or last[1] != "invalid_response"
            or "outside the declared call contract" not in (last[4] or "")
            or original.get("config", {}).get("llm", {}).get("model_name")
            != "deepseek-flash"
            or [r[0] for r in rows]
            != [f"{name}-{i:04d}" for i in range(1, len(rows) + 1)]
        ):
            raise ValueError("Editor interruption has unresolved or unrelated requests")
        files = document["edited_files"]
        inputs = original['edit_inputs']
        if files.keys() != inputs.keys():
            raise ValueError('Editor checkpoint changed file membership')
        self.files = files
        self.edits = {}
        for key, row in files.items():
            unchanged = row.get('unchanged_sha256')
            if row['mode'] != inputs[key]['mode'] or (unchanged is not None and unchanged != inputs[key]['sha256']):
                raise ValueError('Editor checkpoint differs from source permissions or input')
            if unchanged is None:
                if not sealed_checkout or not inputs[key]['mode'] & 0o200:
                    raise ValueError('Changed editor file requires a sealed writable checkpoint')
                self.edits[key] = sha256(base64.b64decode(row['data'], validate=True)).hexdigest()
        self.first = json.loads(rows[0][2])
        self.request = json.loads(last[2])
        rejected = json.loads(last[3])["choices"][0]["message"].get("tool_calls", [])
        allowed = {tool["function"]["name"] for tool in self.request["tools"]}
        if not any(tc["function"]["name"] not in allowed for tc in rejected):
            raise ValueError("No undeclared tool in the terminal provider receipt")
        self.prior_turns = len(rows) - 1
        self.remaining = original["config"]["max_turns"] - self.prior_turns
        if self.remaining < 1 or document["native_result"]["turns"] != len(rows):
            raise ValueError("Original editor turn budget exhausted or inconsistent")
        self.receipt = {
            "ledger": str(db),
            "interrupted_call": last[0],
            "prior_successful_calls": self.prior_turns,
            "last_request_sha256": sha256(last[2].encode()).hexdigest(),
            "unchanged_files": len(files)-len(self.edits),
            "restored_file_hashes": self.edits,
            "remaining_native_turns": self.remaining,
        }
        self.aliases = {}

    def restore(self, checkout):
        if self.edits:
            from trustrsi.legacy.native_container import apply_export
            apply_export(checkout,{relocate(k,self.aliases):v for k,v in self.files.items()})

    def verify_export(self, document):
        for name, checksum in self.edits.items():
            key = relocate(name,self.aliases)
            row = document['edited_files'].get(key)
            if row and 'unchanged_sha256' in row:
                if row['unchanged_sha256'] != checksum:
                    raise ValueError('Resumed editor changed its initial checkpoint')
                document['edited_files'][key] = {'data':self.files[name]['data'],'mode':row['mode']}

    def bind(self, invoke, out):
        prefix = [
            {
                k: relocate(v, self.aliases) if k == "content" else v
                for k, v in m.items()
            }
            for m in self.request["messages"]
        ]
        # Tool arguments may themselves reference native temporary checkouts.
        for m in prefix:
            if m.get("tool_calls"):
                m["tool_calls"] = [
                    {
                        **tc,
                        "function": {
                            **tc["function"],
                            "arguments": relocate(
                                tc["function"]["arguments"], self.aliases
                            ),
                        },
                    }
                    for tc in m["tool_calls"]
                ]
        prefix.append(
            {
                "role": "user",
                "content": "The tool request was rejected before execution. Use only the declared tools. Use write_file with its declared arguments for a file write. Finish when the edit is complete.",
            }
        )
        original = [
            {**m, "content": relocate(m.get("content"), self.aliases)}
            for m in self.first["messages"]
        ]
        write_json(
            out / "continued-turn.json",
            {**self.receipt, "reference_aliases": self.aliases},
        )

        def continue_chat(protocol, body, request_id=None):
            if protocol != "chat" or body["messages"][: len(original)] != original:
                raise ValueError(
                    "New native editor prompt differs from historical editor context"
                )
            if body.get("tools") and body["tools"] != self.request["tools"]:
                raise ValueError("Native editor tools changed")
            return invoke(
                protocol,
                {**body, "messages": prefix + body["messages"][len(original) :]},
                request_id=request_id,
            )

        return continue_chat


def extend_prefix(prefix, extension, recipe):
    """Add complete calls from the failed continuation and one settled, interrupted edit."""
    from trustrsi.deepseek_debug import ledger_status

    run = Path(extension["directory"]).resolve()
    manifest = run / "manifest.json"
    m = json.loads(manifest.read_bytes())
    if (
        digest(manifest) != extension["manifest_sha256"]
        or m["invocation_prefix"]
        != {k: v for k, v in recipe["invocation_prefix"].items() if k != "extension"}
        or json.loads((run / "status.json").read_bytes())["status"] != "failed"
        or (run / "trust/selection.json").exists()
        or m["image"] != prefix.image
        or m["upstream_commit"] != prefix.upstream
    ):
        raise ValueError("Unbound intermediate run")
    for key in (
        "algorithm",
        "source",
        "audits",
        "harness",
        "model",
        "worker",
        "target",
        "budget",
        "data_sha256",
        "audit_schedule",
        "environments",
        "evaluators",
    ):
        if m.get(key) != recipe.get(key):
            raise ValueError("Intermediate recipe changed: " + key)
    ledger = ledger_status(run / "provider-chat")
    if (
        ledger["model"] != "deepseek-flash"
        or ledger["endpoint"] != "https://api.deepseek.com/chat/completions"
    ):
        raise ValueError("Unexpected intermediate provider")
    calls = {}
    for row in ledger["calls"]:
        calls.setdefault(row["call_id"].rsplit("-", 1)[0], []).append(row["state"])
    inherited = set()
    original_names = set(prefix.pending)
    for p in sorted((run / "invocations").iterdir()):
        if (p/'continued-final.json').exists():
            tail=prefix.tails.get(p.name)
            if p.name in calls or not hasattr(tail,'verify_closed'):
                raise ValueError('Unexpected intermediate final-answer witness')
            tail.verify_closed(p)
            del prefix.tails[p.name]
            inherited.add(p.name)
            prefix.extra[p.name]=run
            prefix.pending[p.name]={name:digest(p/name) for name in ('input.json','result.json','process.json')}
            continue
        reuse = p / "reused.json"
        if reuse.exists():
            witness = json.loads(reuse.read_bytes())
            if (
                p.name not in prefix.pending
                or witness["hashes"] != prefix.pending[p.name]
                or Path(witness["source"]).resolve()
                != prefix.source / "invocations" / p.name
            ):
                raise ValueError("Unverified intermediate reuse")
            inherited.add(p.name)
            continue
        if p.name in prefix.pending or p.name not in calls:
            raise ValueError("Duplicate or unbilled intermediate invocation")
        proc = json.loads((p / "process.json").read_bytes())
        states = calls.pop(p.name)
        if proc["returncode"] or proc["inference_calls"] != len(states):
            raise ValueError("Incomplete intermediate invocation")
        if set(states) != {"success"}:
            if prefix.tails or not p.name.startswith("worker-"):
                raise ValueError("Expected a single interrupted editor")
            prefix.tails[p.name] = EditorTail(
                run,
                p.name,
                json.loads((p / "input.json").read_bytes()),
                json.loads((p / "result.json").read_bytes())["document"],
                states,
                sealed_checkout=extension.get('editor_result_sha256')==digest(p/'result.json'),
            )
        prefix.extra[p.name] = run
        prefix.pending[p.name] = {
            k: digest(p / k) for k in ("input.json", "result.json", "process.json")
        }
    if (
        calls
        or inherited != original_names
        or len(prefix.tails) != 1
    ):
        raise ValueError("Incomplete chain of original and intermediate receipts")
    if hasattr(prefix, 'usage'):
        from .invocation_prefix import settled_spend
        n=len(ledger['calls'])
        prefix.usage['requests']+=n
        prefix.usage['input_tokens']+=ledger['accounted_input']
        prefix.usage['output_tokens']+=ledger['accounted_output']
        prefix.spent+=settled_spend(run,n)
    prefix.history = run
