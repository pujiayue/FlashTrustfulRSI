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
_OLD_TRUNCATION_FEEDBACK = (
    "Your previous response was truncated and its planned action has not run. Continue from the last actual tool "
    "result. Make one minimal edit using the declared write_file tool if needed. Keep your response short. "
    "If you already completed the edit, return the required final text now."
)


def reference_aliases(old_prompt, new_prompt):
    """Match native temporary reference directories by module, never by position alone."""
    if old_prompt.startswith("[RRSI: propose]") and new_prompt.startswith("[RRSI: propose]"):
        pattern = r"(rrsi-evidence-[a-z0-9_]+)/(context\.json|current-diff\.txt)"
        original = re.findall(pattern, old_prompt)
        observed = re.findall(pattern, new_prompt)
        names = {"context.json", "current-diff.txt"}
        if ({name for _, name in original} != names or {name for _, name in observed} != names
                or len({root for root, _ in original}) != 1 or len({root for root, _ in observed}) != 1):
            return {}
        aliases = {original[0][0]: observed[0][0]}
        return aliases if relocate(old_prompt, aliases) == new_prompt else {}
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


def rebase_single_snapshot_history(old, new, snapshot, source, target):
    """Rebase only verified disposable paths in a Meta-Harness proposer request."""
    def layout(payload):
        history, = set(re.findall(r"`(history-[a-z0-9_]+)/index\.json`", payload["prompt"]))
        pattern = re.compile(re.escape(history) + r"/(sources/checkout-[a-z0-9_]+)/")
        checkout, = {match[1] for key in payload["edit_inputs"] if (match := pattern.match(key))}
        index = f"{history}/index.json"
        content = json.dumps([{"snapshot_id": snapshot, "parent_id": None, "directory": checkout}],
                             ensure_ascii=False, indent=2)
        checksum = sha256(content.encode()).hexdigest()
        if payload["edit_inputs"][index]["sha256"] != checksum:
            raise ValueError("Meta-Harness history index differs from the native seed")
        return history, checkout, index, checksum

    old_root, old_checkout, old_index, old_hash = layout(old)
    new_root, new_checkout, new_index, new_hash = layout(new)
    record = "trajectories/00001-baseline.json"

    def baseline(payload, run, history, *, archived_checksum=None):
        file = run / "trust/native" / record
        key = f"{history}/{record}"
        checksum = digest(file)
        document = json.loads(file.read_bytes())
        row, = document["trajectories"]
        config = row["messages"][0]["config"]
        seed = Path(config["source_dir"]).resolve()
        archived_reuse = checksum == archived_checksum and seed == source / "seed"
        if (payload["edit_inputs"][key]["sha256"] != checksum or document["snapshot_id"] != snapshot
                or (seed != run / "seed" and not archived_reuse)):
            raise ValueError("Meta-Harness baseline does not match the original execution")
        del config["source_dir"]
        return key, checksum, document

    old_baseline, original, before = baseline(old, source, old_root)
    new_baseline, observed, after = baseline(new, target, new_root, archived_checksum=original)
    if before != after:
        raise ValueError("Meta-Harness baseline changed beyond its disposable source directory")
    old["edit_inputs"][old_index]["sha256"] = new_hash
    old["edit_inputs"][old_baseline]["sha256"] = observed
    return ({f"{old_root}/{old_checkout}": f"{new_root}/{new_checkout}", old_root: new_root},
            {new_index: (old_hash, new_hash), new_baseline: (original, observed)})


def relocate(text, aliases):
    if not aliases or not isinstance(text, str):
        return text
    pattern = "|".join(re.escape(k) for k in sorted(aliases, key=len, reverse=True))
    return re.sub(pattern, lambda m: aliases[m.group()], text)


def compact_edit_transport(invoke):
    """Use the declared checkout shell for bounded edits in large source files."""
    def restricted(protocol, body, request_id=None):
        tools = body.get("tools", ())
        if any(t["function"]["name"] == "shell" for t in tools):
            body = {**body, "tools": [t for t in tools if t["function"]["name"] != "write_file"]}
        return invoke(protocol, body, request_id=request_id)

    return restricted


def verify_added_editor_file(run, worker, filename, *, write_turn, rejected_turn):
    """Bind a new exported file to a completed write before an invalid tool turn."""
    from .provider_receipts import settled, verified_invalid_chat_reply

    original = run / "invocations" / worker
    inputs = json.loads((original / "input.json").read_bytes())["edit_inputs"]
    exported = json.loads((original / "result.json").read_bytes())["document"]["edited_files"]
    rejected = f"{worker}-{rejected_turn:04d}"
    receipt = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", rejected)
    if receipt is None:
        raise ValueError("Missing the original editor rejection")
    _, request, _ = receipt
    endpoint = "https://api.deepseek.com/chat/completions"
    previous, = (reply for name, _, reply, *_ in settled(run, "chat", endpoint, witnessed_rejection=rejected)
                 if name == f"{worker}-{write_turn:04d}")
    choice, = previous["choices"]
    written, = choice["message"]["tool_calls"]
    function = written["function"]
    args = json.loads(function["arguments"])
    data = base64.b64decode(exported[filename]["data"], validate=True)
    messages = request["messages"]
    before, = (i for i, row in enumerate(messages) if row.get("tool_calls") == [written])
    if (
        set(exported) - set(inputs) != {filename} or set(inputs) - set(exported)
        or choice["finish_reason"] != "tool_calls" or function["name"] != "write_file"
        or set(args) != {"path", "content"} or args["path"] != filename or not 0 < len(data) <= 32768
        or not isinstance(args["content"], str) or args["content"].encode() != data
        or messages[before + 1] != {"role": "tool", "tool_call_id": written["id"], "content": f"Wrote {filename}"}
    ):
        raise ValueError("New editor file does not match its completed authorized write")
    return {filename: sha256(data).hexdigest()}


def verify_edited_checkpoint(run, worker, writes, *, rejected_turn):
    """Check existing-file edits against settled write receipts in the rejected request."""
    from .provider_receipts import settled, verified_invalid_chat_reply

    directory = run / "invocations" / worker
    original = json.loads((directory / "input.json").read_bytes())["edit_inputs"]
    exported = json.loads((directory / "result.json").read_bytes())["document"]["edited_files"]
    changed = {path for path, record in exported.items() if "data" in record}
    if exported.keys() != original.keys() or changed != writes.keys():
        raise ValueError("Editor checkpoint did not change exactly the expected existing files")
    stopped = f"{worker}-{rejected_turn:04d}"
    rejection = verified_invalid_chat_reply(run / "provider-chat/deepseek-debug.sqlite3", stopped)
    if rejection is None:
        raise ValueError("Missing verified editor interruption")
    messages = rejection[1]["messages"]
    archived = {
        name: response for name, _, response, *_ in settled(
            run, "chat", "https://api.deepseek.com/chat/completions", witnessed_rejection=stopped,
        ) if name.startswith(worker + "-")
    }
    for path, turn in writes.items():
        response = archived[f"{worker}-{turn:04d}"]
        choice, = response["choices"]
        calls = choice["message"]["tool_calls"]
        written, = (call for call in calls if call["function"]["name"] == "write_file"
                    and json.loads(call["function"]["arguments"]).get("path") == path)
        args = json.loads(written["function"]["arguments"])
        data = base64.b64decode(exported[path]["data"], validate=True)
        index, = (i for i, row in enumerate(messages) if row.get("tool_calls") == calls)
        witness, = (row for row in messages[index + 1:] if row.get("tool_call_id") == written["id"])
        if (choice["finish_reason"] != "tool_calls" or set(args) != {"path", "content"}
                or args["content"].encode() != data
                or witness != {"role": "tool", "tool_call_id": written["id"], "content": f"Wrote {path}"}):
            raise ValueError(f"Existing editor file differs from its settled write: {path}")


class EditorTail:
    def __init__(self, run, name, original, document, calls, *, sealed_checkout=False,
                 allow_truncated=False, allowed_additions=None, budget_stop=False,
                 allow_placeholder_redaction=False, normalized_history=()):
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
            or last[1] != ("success" if budget_stop else "invalid_response")
            or original.get("config", {}).get("llm", {}).get("model_name")
            != "deepseek-flash"
            or [r[0] for r in rows]
            != [f"{name}-{i:04d}" for i in range(1, len(rows) + 1)]
        ):
            raise ValueError("Editor interruption has unresolved or unrelated requests")
        files = document["edited_files"]
        inputs = original['edit_inputs']
        additions = allowed_additions or {}
        if files.keys() != inputs.keys() | additions.keys() or inputs.keys() & additions.keys():
            raise ValueError('Editor checkpoint changed file membership')
        self.files = files
        self.edits = {}
        for key, row in files.items():
            if key in additions:
                if (not sealed_checkout or row.get('mode') != 0o644 or set(row) != {'mode', 'data'}
                        or sha256(base64.b64decode(row['data'], validate=True)).hexdigest() != additions[key]):
                    raise ValueError('Added editor checkpoint file differs from its verified write')
                self.edits[key] = additions[key]
                continue
            unchanged = row.get('unchanged_sha256')
            same_hash = unchanged == inputs[key]['sha256']
            normalized_mode = (
                sealed_checkout and key in normalized_history and same_hash
                and (inputs[key]['mode'], row['mode']) == (0o664, 0o644)
            )
            if (row['mode'] != inputs[key]['mode'] and not normalized_mode
                    or unchanged is not None and not same_hash):
                raise ValueError('Editor checkpoint differs from source permissions or input')
            if key in normalized_history and not same_hash:
                raise ValueError('Editor changed the read-only native history')
            if unchanged is None:
                if not sealed_checkout or not inputs[key]['mode'] & 0o200:
                    raise ValueError('Changed editor file requires a sealed writable checkpoint')
                self.edits[key] = sha256(base64.b64decode(row['data'], validate=True)).hexdigest()
        self.first = json.loads(rows[0][2])
        self.request = json.loads(last[2])
        self.native_tools = self.request.get("tools", ())
        self.compact_editor_tools = original.get("compact_editor_tools") is True
        choice = json.loads(last[3])["choices"][0]
        self.budget_stop = budget_stop
        if budget_stop:
            self.request = _unbilled_editor_request(
                run, name, document, rows, self.request, choice,
                allow_placeholder_redaction=allow_placeholder_redaction,
            )
        rejected = choice["message"].get("tool_calls", [])
        self.rejected_tools = rejected
        allowed = {tool["function"]["name"] for tool in self.request.get("tools", ())}
        self.truncated = (
            allow_truncated and last[4] == "ValueError: Empty or truncated completion"
            and choice["finish_reason"] == "length"
        )
        self.long_write = any(
            call["function"]["name"] == "write_file"
            and len(call["function"]["arguments"]) > 32768 for call in rejected
        )
        self.long_shell = (
            len(rejected) == 1 and rejected[0]["function"]["name"] == "shell"
            and len(rejected[0]["function"]["arguments"]) > 32768
        )
        if not self.truncated and not budget_stop and (
            "outside the declared call contract" not in (last[4] or "")
            or not any(tc["function"]["name"] not in allowed for tc in rejected)
        ):
            raise ValueError("Terminal provider receipt does not show the expected interruption")
        self.prior_turns = len(rows) if budget_stop else len(rows) - 1
        self.remaining = original["config"]["max_turns"] - self.prior_turns
        if self.remaining < 1 or document["native_result"]["turns"] != self.prior_turns + 1:
            raise ValueError("Original editor turn budget exhausted or inconsistent")
        self.receipt = {
            "ledger": str(db),
            "interrupted_call": f"{name}-{len(rows) + 1:04d}" if budget_stop else last[0],
            "prior_successful_calls": self.prior_turns,
            "last_request_sha256": sha256(last[2].encode()).hexdigest(),
            "unchanged_files": len(files)-len(self.edits),
            "restored_file_hashes": self.edits,
            "remaining_native_turns": self.remaining,
        }
        self.aliases = {}
        self.history_hashes = {}
        self.normalized_history = normalized_history
        self.withheld_tools = ()
        if budget_stop:
            self.receipt["interruption"] = "unbilled_request_budget"

    def attach_previous_attempt(self, previous, witness, *, restore_bounded_file_write=False,
                                keep_narrowed_tools=False):
        """Bind a second continuation to the original prompt and bounded editor turn budget."""
        previous.aliases = witness["reference_aliases"]
        if witness != {**previous.receipt, "reference_aliases": previous.aliases}:
            raise ValueError("Original editor continuation receipt differs")
        first_request = self.first["messages"]
        legacy_feedback = (
            _OLD_TRUNCATION_FEEDBACK
            if previous.truncated and first_request
            and first_request[-1] == {"role": "user", "content": _OLD_TRUNCATION_FEEDBACK}
            else None
        )
        expected, original = previous._contexts(feedback_override=legacy_feedback)
        inherited = self.request["messages"][:len(first_request)]
        if first_request != expected or inherited != expected or not (
            self.truncated or restore_bounded_file_write or keep_narrowed_tools
        ):
            raise ValueError("Intermediate editor history did not extend its sealed prefix")
        if keep_narrowed_tools:
            if (self.truncated or previous.withheld_tools != ("write_file",) or self.edits
                    or [row["function"]["name"] for row in self.rejected_tools] != ["write_file"]
                    or {tool["function"]["name"] for tool in self.native_tools}
                    != {tool["function"]["name"] for tool in previous.native_tools} - {"write_file"}):
                raise ValueError("Expected only the withheld writer to be rejected without a checkpoint change")
            self.withheld_tools = previous.withheld_tools
            self.receipt["withheld_tools"] = list(self.withheld_tools)
            self.final_prompt = (
                "The previous write_file action was rejected and did not run. Use the declared shell tool for "
                "one small change to the assigned editable file. Keep any helper commands temporary and do "
                "not replace a complete source file. Finish once the change has been verified."
            )
        if restore_bounded_file_write:
            (rejected,) = self.rejected_tools
            function = rejected["function"]
            args = json.loads(function["arguments"])
            if (
                self.truncated or previous.withheld_tools != ("write_file",)
                or function["name"] != "write_file" or set(args) != {"path", "content"}
                or not isinstance(args["path"], str) or not isinstance(args["content"], str)
                or not 0 < len(args["content"].encode()) <= 8192
                or not self.files.get(args["path"], {}).get("mode", 0) & 0o200
            ):
                raise ValueError("Expected a short historical write to an existing writable editor file")
            self.receipt["restored_bounded_file_write"] = {"path": args["path"], "bytes": len(args["content"].encode())}
        self.first = {**self.first, "messages": original}
        self.native_tools = previous.native_tools
        self.prior_turns += previous.prior_turns
        self.remaining -= previous.prior_turns
        if self.remaining < 1:
            raise ValueError("Original editor turn budget exhausted across both attempts")
        self.receipt.update(
            prior_successful_calls=self.prior_turns,
            remaining_native_turns=self.remaining,
            previous_interruption=previous.receipt,
        )

    def withhold_full_file_writes(self):
        tools = {tool["function"]["name"] for tool in self.native_tools}
        if (not self.truncated or not self.long_write or "shell" not in tools
                or ("write_file" not in tools and not self.compact_editor_tools)):
            raise ValueError("Narrowing the editor schema requires its witnessed long-file truncation")
        self.withheld_tools = ("write_file",)
        self.receipt["withheld_tools"] = list(self.withheld_tools)

    def finish_text_only(self):
        if not self.truncated or self.native_tools or self.request.get("tool_choice") != "none":
            raise ValueError("A no-tools finalizer requires the witnessed truncated final response")
        self.remaining = 0
        self.receipt["remaining_native_turns"] = 0
        self.final_prompt = (
            "Give the required final response concisely. Only describe changes already applied in the "
            "checkout. If no edit was made, say so. Do not emit a simulated tool call."
        )

    def restore(self, checkout):
        if self.edits:
            from trustrsi.legacy.native_container import apply_export
            files = {relocate(k, self.aliases): v for k, v in self.files.items()}
            for path, (old_hash, new_hash) in self.history_hashes.items():
                if files[path].get("unchanged_sha256") != old_hash:
                    raise ValueError("The editor changed the archived native history")
                files[path] = {**files[path], "unchanged_sha256": new_hash}
            apply_export(checkout, files)

    def verify_export(self, document):
        exported = document['edited_files']
        for name in self.normalized_history:
            path = relocate(name, self.aliases)
            row = self.files[name]
            checksum = self.history_hashes.get(path, (None, row['unchanged_sha256']))[1]
            if exported.get(path) != {'unchanged_sha256': checksum, 'mode': row['mode']}:
                raise ValueError("The resumed editor changed native history")
        for name, checksum in self.edits.items():
            key = relocate(name,self.aliases)
            row = exported.get(key)
            if row and 'unchanged_sha256' in row:
                if row['unchanged_sha256'] != checksum:
                    raise ValueError('Resumed editor changed its initial checkpoint')
                document['edited_files'][key] = {'data':self.files[name]['data'],'mode':row['mode']}

    def _contexts(self, *, feedback_override=None):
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
        feedback = (
            "Your previous response was truncated and its planned action has not run. Continue from the last actual tool "
            "result. Avoid transmitting a whole long file. If you must edit a long file, use the already declared shell "
            "tool for a small targeted text change within the assigned editable checkout. For a short file you may use "
            "write_file. Preserve unrelated content. If the edit is complete, return the required final text now."
            if self.truncated else
            "The tool request was rejected before execution. Use only the declared tools. Use write_file with its "
            "declared arguments for a file write. Finish when the edit is complete."
        )
        if self.withheld_tools:
            feedback += " Full-file writing is unavailable for this turn. Use only the advertised tools."
        if not getattr(self, "budget_stop", False):
            prefix.append({"role": "user", "content": feedback_override or getattr(self, "final_prompt", feedback)})
        original = [
            {**m, "content": relocate(m.get("content"), self.aliases)}
            for m in self.first["messages"]
        ]
        return prefix, original

    def bind(self, invoke, out):
        prefix, original = self._contexts()
        write_json(
            out / "continued-turn.json",
            {**self.receipt, "reference_aliases": self.aliases},
        )

        def continue_chat(protocol, body, request_id=None):
            if protocol != "chat" or body["messages"][: len(original)] != original:
                raise ValueError(
                    "New native editor prompt differs from historical editor context"
                )
            if body.get("tools") and body["tools"] != self.native_tools:
                raise ValueError("Native editor tools changed")
            tools = body.get("tools")
            if self.withheld_tools and tools:
                tools = [item for item in tools if item["function"]["name"] not in self.withheld_tools]
                body = {**body, "tools": tools}
            return invoke(
                protocol,
                {**body, "messages": prefix + body["messages"][len(original) :]},
                request_id=request_id,
            )

        return continue_chat


def _unbilled_editor_request(run, name, document, rows, request, choice, *, allow_placeholder_redaction=False):
    from .provider_receipts import settled

    witnessed = [r[0] for r in settled(run, "chat", "https://api.deepseek.com/chat/completions")
                 if r[0].startswith(name + "-")]
    if witnessed != [row[0] for row in rows]:
        raise ValueError("Missing native budget-stop receipts")
    return _unbilled_native_request(document, request, choice, allow_placeholder_redaction=allow_placeholder_redaction)


def _unbilled_native_request(document, request, choice, *, allow_placeholder_redaction=False):
    """Rebuild the request the local budget rejected before contacting DeepSeek."""
    native = document["native_result"]
    messages = native["messages"]
    preceding = request["messages"]
    archived_prefix = messages[:len(preceding)]
    if allow_placeholder_redaction:
        # The local relay's inert placeholder can be redacted in a native tool transcript.
        archived_prefix = [
            {**stored, "content": supplied["content"]}
            if (stored.get("role") == supplied.get("role") == "tool"
                and supplied["content"].replace("no-secret", "[REDACTED]") == stored["content"])
            else stored
            for stored, supplied in zip(archived_prefix, preceding, strict=True)
        ]
    last = choice["message"]
    returned = messages[len(preceding) + 1:]
    ids = [entry["id"] for entry in last.get("tool_calls", ())]
    if (archived_prefix != preceding
            or messages[len(preceding):len(preceding) + 1] != [last]
            or choice["finish_reason"] != "tool_calls" or not ids
            or any(item.get("role") != "tool" or not isinstance(item.get("content"), str) for item in returned)
            or sorted(item["tool_call_id"] for item in returned) != sorted(ids)
            or "'message': 'BudgetExceeded'" not in native["stop_reason"]):
        raise ValueError("The archived native transcript does not witness an unbilled request")
    return {**request, "messages": [*preceding, last, *returned]}


def _finished_editor_checkpoint(previous, path, count):
    witness = json.loads((path / "continued-turn.json").read_bytes())
    previous.aliases = witness["reference_aliases"]
    if witness != {**previous.receipt, "reference_aliases": previous.aliases}:
        raise ValueError("Finished editor did not carry its interruption witness")
    expected, _ = previous._contexts()
    ledger = path.parent.parent / "provider-chat/deepseek-debug.sqlite3"
    with closing(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            "SELECT call_id,status,request,response,request_hash FROM calls "
            "WHERE substr(call_id,1,?)=? ORDER BY call_id",
            (len(path.name) + 1, path.name + "-"),
        ).fetchall()
    endpoint = "https://api.deepseek.com/chat/completions"
    if len(rows) != count or not all(
        ident == f"{path.name}-{index:04d}"
        and state == "success"
        and sha256((endpoint + "\0" + question).encode()).hexdigest() == checksum
        and json.loads(question)["model"] == json.loads(reply)["model"] == "deepseek-flash"
        for index, (ident, state, question, reply, checksum) in enumerate(rows, 1)
    ):
        raise ValueError("Finished editor official receipts do not match")
    original = json.loads(rows[0][2])
    final = json.loads(rows[-1][3])["choices"][0]
    document = json.loads((path / "result.json").read_bytes())["document"]["native_result"]
    if (
        original["messages"] != expected
        or (original.get("tools") and original["tools"] != [
            tool for tool in previous.native_tools
            if tool["function"]["name"] not in previous.withheld_tools
        ])
        or document["stop_reason"] != "completed"
        or final["finish_reason"] != "stop"
        or final["message"]["content"] != document["answer"]
    ):
        raise ValueError("Finished editor outcome was replaced or did not complete")


def extend_prefix(prefix, extension, recipe, *, archived_source=None):
    """Add complete calls from the failed continuation and one settled, interrupted edit."""
    from trustrsi.deepseek_debug import ledger_status

    run = Path(extension["directory"]).resolve()
    manifest = run / "manifest.json"
    m = json.loads(manifest.read_bytes())
    binding = {key: value for key, value in recipe["invocation_prefix"].items() if key != "extension"}
    preceding = extension.get("preceding")
    if preceding is not None:
        binding["extension"] = preceding
    if (
        digest(manifest) != extension["manifest_sha256"]
        or m["invocation_prefix"] != binding
        or json.loads((run / "status.json").read_bytes())["status"] != "failed"
        or (run / "trust/selection.json").exists()
        or m["image"] != prefix.image
        or m["upstream_commit"] != prefix.upstream
    ):
        raise ValueError("Unbound intermediate run")
    research_stop = extension.get("unbilled_research_editor_stop") is True
    integration = extension.get("integration_finalizer") is True
    archived_budget = recipe["budget"]
    if (extension.get("spreadsheet_source_budget") is True
            and (preceding or {}).get("spreadsheet_source_budget") is True):
        if archived_source is None:
            raise ValueError("Spreadsheet budget continuation requires the original source archive")
        archived_budget = archived_source.intermediate_budget(archived_budget, extension)
    if research_stop:
        limit = extension["previous_request_limit"]
        if archived_source is None or preceding is None or not 0 < limit - archived_budget["requests"] <= 120:
            raise ValueError("Expected the verified research editor continuation budget")
        archived_budget = {**archived_budget, "requests": limit}
    if integration:
        limit = extension["previous_request_limit"]
        if (archived_source is not None or not (preceding or {}).get("unbilled_source_budget_stop")
                or not 0 < limit - archived_budget["requests"] <= 160
                or extension["terminal_editor"] != max(p.name for p in (run / "invocations").glob("worker-*"))):
            raise ValueError("Expected the integration finalizer after the sealed source continuation")
        archived_budget = {**archived_budget, "requests": limit}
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
        expected = archived_budget if key == "budget" else recipe.get(key)
        if m.get(key) != expected:
            raise ValueError("Intermediate recipe changed: " + key)
    if preceding is not None:
        extend_prefix(prefix, preceding, {**recipe, "invocation_prefix": binding},
                      archived_source=archived_source)
    if extension.get("spreadsheet_source_budget") is True and m.get("replayed_usage") != {
        **prefix.usage, "accounted_units": prefix.spent,
    }:
        raise ValueError("Spreadsheet continuation usage disagrees with the original provider receipts")
    ledger = ledger_status(run / "provider-chat")
    if (
        ledger["model"] != "deepseek-flash"
        or ledger["endpoint"] != "https://api.deepseek.com/chat/completions"
    ):
        raise ValueError("Unexpected intermediate provider")
    budget_stop = extension.get("unbilled_editor_budget_stop") is True
    if research_stop and (
        budget_stop or m.get("replayed_usage", {}).get("requests") != prefix.usage["requests"]
        or prefix.usage["requests"] + len(ledger["calls"]) != archived_budget["requests"]
        or extension["terminal_editor"] != max(p.name for p in (run / "invocations").glob("worker-*"))
        or "'message': 'BudgetExceeded'" not in json.loads((run / "status.json").read_bytes())["error"]
    ):
        raise ValueError("Expected the sealed research editor at its unbilled request ceiling")
    source_stop = extension.get("unbilled_source_budget_stop") is True
    if source_stop and (
        budget_stop or archived_source is not None or preceding is not None
        or m.get("replayed_usage", {}).get("requests") != prefix.usage["requests"]
        or prefix.usage["requests"] + len(ledger["calls"]) != m["budget"]["requests"]
        or extension["terminal_source"] != max(path.name for path in (run / "invocations").glob("source-*"))
        or "'message': 'BudgetExceeded'" not in json.loads((run / "status.json").read_bytes())["error"]
    ):
        raise ValueError("Expected the native source stop at its unbilled development request ceiling")
    if budget_stop and (
        archived_source is not None or preceding is not None or prefix.tails
        or m.get("replayed_usage", {}).get("requests") != prefix.usage["requests"]
        or prefix.usage["requests"] + len(ledger["calls"]) != m["budget"]["requests"]
        or extension.get("terminal_editor") != max(path.name for path in (run / "invocations").glob("worker-*"))
    ):
        raise ValueError("Expected the settled editor at the native development request ceiling")
    calls = {}
    for row in ledger["calls"]:
        calls.setdefault(row["call_id"].rsplit("-", 1)[0], []).append(row["state"])
    auxiliary = archived_source.extend(run, recipe, calls, extension) if archived_source is not None else ()
    source_boundary = getattr(archived_source, "budget_boundary", None)
    background = extension.get('claude_background_notice')
    if background:
        from .claude_source import ClaudeBackgroundTail, source_messages

        if (not prefix.archived_claude_source or preceding is not None or archived_source is not None
                or background['invocation'] != max(path.name for path in (run/'invocations').glob('source-*'))):
            raise ValueError('Expected a single terminal Claude source interruption')
        counts = {}
        auxiliary = source_messages(run, counts)
        if counts.keys() & calls.keys():
            raise ValueError('Claude sources must use the isolated Messages ledger')
        for name, count in counts.items():
            calls[name] = ['success'] * count
    inherited = set()
    original_names = set(prefix.pending)
    for p in sorted((run / "invocations").iterdir()):
        if archived_source is not None and p.name.startswith("source-"):
            continue
        if source_boundary is not None and p.name == source_boundary.unbilled_worker:
            if p.name in calls or p.name in prefix.pending:
                raise ValueError("The unbilled worker overlaps a paid invocation")
            continue
        if source_stop and p.name == extension.get("unbilled_worker"):
            result = p / "result.json"
            inputs, proc, doc = (json.loads((p / name).read_bytes())
                                 for name in ("input.json", "process.json", "result.json"))
            native = doc["document"]["native_result"]
            edits = doc["document"]["edited_files"]
            if (p.name in calls or p.name in prefix.pending
                    or p.name != max(path.name for path in (run / "invocations").glob("worker-*"))
                    or digest(result) != extension["unbilled_worker_result_sha256"]
                    or not inputs["editing"] or proc["returncode"] or proc["inference_calls"] != 1
                    or native["turns"] != 1 or native["usage"]
                    or "'message': 'BudgetExceeded'" not in native["stop_reason"]
                    or edits.keys() != inputs["edit_inputs"].keys()
                    or any(edits[key].get("unchanged_sha256") != info["sha256"]
                           for key, info in inputs["edit_inputs"].items())):
                raise ValueError("Expected an untouched worker checkout at the same unbilled stop")
            continue
        previous = prefix.tails.get(p.name)
        witness_path = p / "continued-turn.json"
        verify_completed = getattr(previous, "verify_settled_completion", None)
        if verify_completed is not None:
            if calls.pop(p.name, ()) != ["success"]:
                raise ValueError("The repaired worker needs one settled official response")
            verify_completed(p, extension)
            del prefix.tails[p.name]
            inherited.add(p.name)
            prefix.extra[p.name] = run
            prefix.pending[p.name] = {
                name: digest(p / name) for name in ("input.json", "result.json", "process.json")
            }
            continue
        if integration and (p / "continued-source-budget.json").exists():
            from .final_answer import SourceBudgetTail

            states = calls.pop(p.name, ())
            if not isinstance(previous, SourceBudgetTail) or set(states) != {"success"}:
                raise ValueError("Expected the completed source continuation")
            previous.verify_closed(run, p, len(states))
            del prefix.tails[p.name]
            inherited.add(p.name)
            prefix.extra[p.name] = run
            prefix.pending[p.name] = {name: digest(p / name) for name in ("input.json", "result.json", "process.json")}
            continue
        if (
            type(previous) is EditorTail
            and extension.get("terminal_editor") == p.name
            and witness_path.is_file()
            and extension.get("spreadsheet_source_budget") is not True
        ):
            states = calls.pop(p.name, ())
            document = p / "result.json"
            proc = json.loads((p / "process.json").read_bytes())
            if (
                not states or states[-1] != "invalid_response"
                or proc["returncode"] or proc["inference_calls"] != len(states)
                or extension["editor_result_sha256"] != digest(document)
                or extension["continued_turn_sha256"] != digest(witness_path)
            ):
                raise ValueError("Intermediate editor checkpoint is not sealed")
            tail = EditorTail(
                run, p.name, json.loads((p / "input.json").read_bytes()),
                json.loads(document.read_bytes())["document"], states,
                sealed_checkout=True, allow_truncated=True,
            )
            tail.attach_previous_attempt(
                previous, json.loads(witness_path.read_bytes()),
                restore_bounded_file_write=extension.get("restore_bounded_file_write") is True,
                keep_narrowed_tools=extension.get("keep_narrowed_tools") is True,
            )
            if extension.get("withhold_full_file_write") is True:
                tail.withhold_full_file_writes()
            prefix.tails[p.name] = tail
            inherited.add(p.name)
            prefix.extra[p.name] = run
            prefix.pending[p.name] = {
                name: digest(p / name) for name in ("input.json", "result.json", "process.json")
            }
            continue
        if archived_source is not None and type(previous) is EditorTail and witness_path.is_file():
            states = calls.pop(p.name, ())
            proc = json.loads((p / "process.json").read_bytes())
            if not states or proc["returncode"] or proc["inference_calls"] != len(states):
                raise ValueError("Incomplete editor checkpoint in TravelPlanner history")
            _finished_editor_checkpoint(previous, p, len(states))
            del prefix.tails[p.name]
            inherited.add(p.name)
            prefix.extra[p.name] = run
            prefix.pending[p.name] = {
                name: digest(p / name) for name in ("input.json", "result.json", "process.json")
            }
            continue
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
                != prefix.original_location(p.name)[1]
            ):
                raise ValueError("Unverified intermediate reuse")
            inherited.add(p.name)
            continue
        if p.name in prefix.pending or p.name not in calls:
            raise ValueError("Duplicate or unbilled intermediate invocation")
        proc = json.loads((p / "process.json").read_bytes())
        states = calls.pop(p.name)
        if background and p.name == background['invocation']:
            doc = json.loads((p/'result.json').read_bytes())['document']
            turns = [row for row in auxiliary if row[0].rsplit('-', 1)[0] == p.name]
            prefix.tails[p.name] = ClaudeBackgroundTail(run, p.name, turns, proc, doc, background)
        elif integration and p.name == extension["terminal_editor"]:
            from .final_answer import IntegrationFinalAnswer

            if (proc["returncode"] or proc.get("wire_errors") or proc["inference_calls"] != len(states)
                    or set(states) != {"success"} or digest(p / "result.json") != extension["editor_result_sha256"]):
                raise ValueError("Unsealed native integration finalizer")
            prefix.tails[p.name] = IntegrationFinalAnswer(run, p.name, len(states))
        elif source_stop and p.name == extension["terminal_source"]:
            from .final_answer import SourceBudgetTail

            result = p / "result.json"
            if (proc["returncode"] or proc.get("wire_errors") or proc["inference_calls"] != len(states) + 1
                    or set(states) != {"success"} or digest(result) != extension["source_result_sha256"]):
                raise ValueError("Unsealed native source budget interruption")
            prefix.tails[p.name] = SourceBudgetTail(run, p, len(states))
        elif (budget_stop or research_stop) and p.name == extension["terminal_editor"]:
            result = p / "result.json"
            if (proc["returncode"] or proc["inference_calls"] != len(states) + 1
                    or set(states) != {"success"} or digest(result) != extension["editor_result_sha256"]):
                raise ValueError("Unsealed native editor budget interruption")
            prefix.tails[p.name] = EditorTail(
                run, p.name, json.loads((p / "input.json").read_bytes()),
                json.loads(result.read_bytes())["document"], states,
                sealed_checkout=True, budget_stop=True, allow_placeholder_redaction=research_stop,
            )
        elif proc["returncode"] or proc["inference_calls"] != len(states):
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
                allow_truncated=archived_source is not None,
                allowed_additions=getattr(archived_source, "editor_checkpoint_additions", {}).get(p.name),
            )
            if extension.get("withhold_full_file_write") is True:
                prefix.tails[p.name].withhold_full_file_writes()
        prefix.extra[p.name] = run
        prefix.pending[p.name] = {
            k: digest(p / k) for k in ("input.json", "result.json", "process.json")
        }
    duplicate_reply = extension.get("normalize_duplicate_reply") is True
    if duplicate_reply:
        from trustrsi.integrations.flashrsi.workers import identical_json_repeat

        terminal = extension["terminal_editor"]
        path = run / "invocations" / terminal
        inputs = json.loads((path / "input.json").read_bytes())
        result_path = path / "result.json"
        answer = json.loads(result_path.read_bytes())["document"]["native_result"]
        state = json.loads((run / "status.json").read_bytes())
        marker = inputs["prompt"].splitlines()[0]
        schema = {"[ModularRSI: analyze]": list, "[ModularRSI: review]": dict}.get(marker)
        if (
            archived_source is None or inputs["editing"] or schema is None
            or extension["editor_result_sha256"] != digest(result_path)
            or terminal != max(p.name for p in (run / "invocations").glob("worker-*"))
            or state.get("error_type") != "JSONDecodeError"
            or not state.get("error", "").startswith("Extra data:")
            or answer["stop_reason"] != "completed"
            or identical_json_repeat(answer["answer"], schema) == answer["answer"]
        ):
            raise ValueError("Expected a sealed duplicate of the same native JSON payload")
    normalization = (
        "prefaced_json_review" if extension.get("normalize_prefaced_review") is True
        else "prefaced_workbook_analysis" if extension.get("normalize_prefaced_analysis") is True
        else None
    )
    if normalization:
        from .worker_reply import SealedWorkerReply

        terminal = extension["terminal_editor"]
        path = run / "invocations" / terminal
        result_path = path / "result.json"
        state = json.loads((run / "status.json").read_bytes())
        if (archived_source is None or prefix.tails or prefix.worker_reply is not None
                or m["algorithm"]["name"] != "modular_rsi"
                or terminal != max(p.name for p in (run / "invocations").glob("worker-*"))
                or terminal not in prefix.extra or prefix.extra[terminal] != run
                or json.loads((path / "input.json").read_bytes())["editing"]
                or extension["editor_result_sha256"] != digest(result_path)
                or state.get("error_type") != "JSONDecodeError"):
            raise ValueError("Expected the sealed terminal ModularRSI reply")
        prefix.worker_reply = SealedWorkerReply.load(run, terminal, normalization, state["error"])
    if (
        calls
        or inherited != original_names
        or len(prefix.tails) != (
            0 if duplicate_reply or normalization or extension.get("incomplete_target") or source_boundary else 1
        )
    ):
        raise ValueError("Incomplete chain of original and intermediate receipts")
    if hasattr(prefix, 'usage'):
        from .invocation_prefix import settled_spend
        n=len(ledger['calls']) + len(auxiliary)
        prefix.usage['requests']+=n
        prefix.usage['input_tokens']+=ledger['accounted_input'] + sum(row[3] for row in auxiliary)
        prefix.usage['output_tokens']+=ledger['accounted_output'] + sum(row[4] for row in auxiliary)
        prefix.spent+=settled_spend(run,n)
    prefix.history = run
