"""Verify a terminal run's ordered source and worker calls before native evolution continues."""

from collections import Counter
from contextlib import closing
from dataclasses import replace
import sqlite3
from hashlib import sha256
import json
import re
from pathlib import Path

from trustrsi.evidence.provenance import digest
from .editor_tail import EditorTail, extend_prefix, reference_aliases, relocate
from trustrsi.provider import write_json


def signature(payload):
    return sha256(
        json.dumps(payload, sort_keys=True, default=dict).encode()
    ).hexdigest()


def settled_spend(source, requests):
    ledger = source/'accounting/cny-scope.sqlite3'
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as db:
        halted, = db.execute('select halted from policy').fetchone()
        count, spent = db.execute('select count(*),sum(accounted) from calls').fetchone()
    if halted is not None or count != requests or spent is None or spent < 0:
        raise ValueError('Original cash ledger does not match settled requests')
    return spent


class InvocationPrefix:
    """Reuse stateless, successful executions in their original role and order."""

    def __init__(self, binding, recipe, image, upstream, *, archived_source=None, terminal_worker=None):
        from trustrsi.deepseek_debug import ledger_status

        self.source = Path(binding["directory"]).resolve()
        manifest = self.source / "manifest.json"
        if digest(manifest) != binding["manifest_sha256"]:
            raise ValueError("Source manifest changed")
        old = json.loads(manifest.read_bytes())
        state = json.loads((self.source / "status.json").read_bytes())
        correction = binding.get("worker_reply_repair")
        archived_triviaqa_analysis = bool(
            isinstance(correction, dict) and correction.get("rule") == "prefaced_json_analysis"
            and archived_source is None
            and set(binding) == {"directory", "manifest_sha256", "worker_reply_repair"}
            and old["scope"] == "development_only" and old["formal_data_used"] is False
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            == ("triviaqa", "modular_rsi", "opencode")
        )
        inherited_binding = old.get("invocation_prefix")
        if (
            state["status"] != "failed"
            or old["model"] != "deepseek-flash"
            or old["runs_formal_eval"]
            or old["upstream_commit"] != upstream
            or old["image"] != image
            or bool(old.get("environments")) != (archived_source is not None)
            or old.get("resume_from")
            or (inherited_binding != getattr(archived_source, "verified_parent", None)
                and not archived_triviaqa_analysis)
            or (self.source / "trust/selection.json").exists()
        ):
            raise ValueError(
                "Expected a terminal stateless development run interrupted before selection"
            )
        inherited = None
        if archived_triviaqa_analysis and inherited_binding:
            if set(inherited_binding) != {"directory", "manifest_sha256"}:
                raise ValueError("Expected the original stateless TriviaQA replay")
            predecessor = Path(inherited_binding["directory"]).resolve()
            if predecessor == self.source:
                raise ValueError("TriviaQA replay cannot inherit itself")
            inherited = InvocationPrefix(inherited_binding, recipe, image, upstream)
            verified_usage = {**inherited.usage, "accounted_units": inherited.spent}
            if old.get("replayed_usage", verified_usage) != verified_usage:
                raise ValueError("TriviaQA inherited provider usage differs from the original ledger")
        self._legacy_worker_retry_without_reason = inherited is not None
        extension = binding.get("extension", {})
        source_budget = extension.get("preceding", {}) if extension.get("integration_finalizer") is True else extension
        if source_budget.get("unbilled_source_budget_stop") is True:
            budget = recipe["budget"]
            prior = old["budget"]
            added = budget["requests"] - prior["requests"]
            pair = old["source"]["name"], old["algorithm"]["name"], old["harness"]
            if (pair != ("aime", "modular_rsi", "miniagent") or archived_source is not None
                or {**prior, "requests": budget["requests"]} != budget
                or not 0 < added <= 160 or not re.fullmatch(r"source-[0-9]{6}", source_budget["terminal_source"])
            ):
                raise ValueError("Only the bounded request count may increase for the sealed native source stop")
            recipe = {**recipe, "budget": prior}
        if extension.get("unbilled_editor_budget_stop") is True:
            budget = recipe["budget"]
            prior = old["budget"]
            if (old["algorithm"]["name"] != "modular_rsi" or not binding.get("worker_reply_repair")
                    or {**prior, "requests": budget["requests"], "input_tokens": budget["input_tokens"]} != budget
                    or budget["requests"] <= prior["requests"] or budget["input_tokens"] < prior["input_tokens"]):
                raise ValueError("Only request and input allowances may expand for the archived editor stop")
            recipe = {**recipe, "budget": prior}
        for key in (
            "algorithm",
            "source",
            "audits",
            "data_sha256",
            "audit_schedule",
            "target",
            "harness",
            "model",
            "worker",
            "controlled_instruction",
            "budget",
            "evaluators",
            "environments",
        ):
            if old.get(key) != recipe.get(key):
                raise ValueError(f"Continuation changed {key}")
        if finding := binding.get("modular_missing_change"):
            if (set(binding) != {"directory", "manifest_sha256", "modular_missing_change"}
                    or terminal_worker is not None or archived_source is not None or old.get("formal_data_used")
                    or (old["source"]["name"], old["algorithm"]["name"], old["harness"], old["worker"]["type"])
                    != ("supergpqa", "modular_rsi", "hermes", "miniagent")
                    or not isinstance(finding, str) or not re.fullmatch(r"worker-[0-9]{6}", finding)):
                raise ValueError("Expected the sealed SuperGPQA analysis with its missing change field")
            from .final_answer import ModularFindingFinalAnswer

            terminal_worker = finding, ModularFindingFinalAnswer(self.source, finding, state.get("error", ""))
        final_only = old["harness"] == "miniagent" and old["algorithm"]["name"] in ("adas", "modular_rsi")
        corrections = ('repair_skill_path', 'editor_rejection', 'digest_evidence_rejection', 'worker_reply_repair')
        if sum(bool(binding.get(key)) for key in corrections) + (terminal_worker is not None) > 1:
            raise ValueError('Select one terminal worker correction')
        self.path_feedback = None
        self.worker_reply = None
        failed_candidate = binding.get("witnessed_candidate_failure")
        self.failed_candidate = None
        if failed_candidate is not None:
            from .candidate_failure import verify_candidate_failure

            if set(binding) != {"directory", "manifest_sha256", "witnessed_candidate_failure"}:
                raise ValueError("Select only the witnessed candidate error")
            self.failed_candidate = verify_candidate_failure(self.source, old, failed_candidate)
        if correction is not None and (
            not isinstance(correction, dict) or correction.keys() != {"invocation", "rule"}
                or correction["rule"] not in ("identical_json_repeat", "modular_analysis_envelope", "extra_review_assessment",
                                          "prefaced_fenced_review", "trailing_review_comma", "rrsi_digest_suffix",
                                          "modular_repeated_empty_analysis", "terminal_json_review",
                                          "missing_analysis_list_opening", "extra_review_target", "prefaced_json_analysis")
        ):
            raise ValueError("Unknown sealed worker output correction")
        office_review = correction and correction["rule"] == "trailing_review_comma"
        if office_review and (archived_source is None or old["source"]["name"] != "officeqa_pro"
                              or old["harness"] != "claude_code"):
            raise ValueError("Expected a witnessed OfficeQA review")
        claude_review = correction and correction["rule"] in (
            "extra_review_assessment", "prefaced_fenced_review", "trailing_review_comma",
        )
        self.archived_claude_source = bool(claude_review and old["harness"] == "claude_code")
        archived_codex_analysis = bool(correction and old["harness"] == "codex" and (
            correction["rule"] == "identical_json_repeat"
            or (correction["rule"] == "modular_analysis_envelope" and old["source"]["name"] == "searchqa")
        ))
        archived_workbook_analysis = bool(
            archived_source is not None and archived_codex_analysis
            and old["source"]["name"] == "rse-spreadsheetbench-verified"
        )
        archived_environment_analysis = bool(
            correction and correction["rule"] in ("missing_analysis_list_opening", "extra_review_target",
                                                   "prefaced_json_analysis", "terminal_json_review",
                                                   "modular_analysis_envelope", "identical_json_repeat")
            and getattr(archived_source, "worker_reply_rule", None) == correction["rule"]
        )
        environment_review = archived_environment_analysis and correction["rule"] in ("extra_review_target", "prefaced_json_analysis")
        self.archived_claude_source |= bool(environment_review and old["harness"] == "claude_code")
        archived_codex_analysis |= bool(environment_review and old["harness"] == "codex")
        archived_codex_analysis |= archived_source is not None and binding.get("finance_incomplete_json_worker") is True and (
            old["source"]["name"], old["algorithm"]["name"], old["harness"]
        ) == ("evopath-finance-subset", "modular_rsi", "codex")
        archived_codex_analysis |= terminal_worker is not None and (
            getattr(archived_source, "worker_reply_rule", None) == "competing_analysis_arrays"
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            == ("browsecomp", "modular_rsi", "codex")
        )
        archived_mini_analysis = bool(
            correction and correction["rule"] == "modular_repeated_empty_analysis"
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"]) == ("searchqa", "modular_rsi", "miniagent")
        )
        archived_mini_review = bool(
            correction and correction["rule"] == "terminal_json_review" and archived_source is None
            and old["scope"] == "development_only" and not old["formal_data_used"]
            and (old["source"]["name"], old["algorithm"]["name"], old["harness"])
            == ("evoagentbench-reasoning-subset", "modular_rsi", "miniagent")
        )
        final_only = final_only and not (archived_mini_analysis or archived_mini_review or environment_review)
        rrsi_digest = bool(correction and correction["rule"] == "rrsi_digest_suffix"
                           and old["algorithm"]["name"] == "rrsi" and old["harness"] == "openclaw")
        skill_path = (binding.get('repair_skill_path') is True and old['harness']=='pi'
                      and old['algorithm']['name']=='skillopt' and old['worker']['type']=='llm')
        if binding.get('repair_skill_path') and not skill_path:
            raise ValueError('Unsupported skill path recovery recipe')
        digest_repair = binding.get('digest_evidence_rejection')
        archived_codex_digest = bool(digest_repair and archived_source is not None
            and (old["source"]["name"], old["harness"]) in {
                ("workbench", "codex"), ("rse-spreadsheetbench-verified", "codex"), ("spreadsheetbench2", "codex"),
            })
        archived_hermes_digest = bool(digest_repair and archived_source is not None
            and (old["source"]["name"], old["harness"]) in {("officeqa_pro", "hermes"), ("spreadsheetbench2", "hermes")})
        archived_codex_editor = bool(binding.get("editor_rejection") and archived_source is not None
            and old["harness"] == "codex" and (old["source"]["name"] == "spreadsheetbench2"
                                              or getattr(archived_source, "codex_editor", False)))
        source_name = old.get('source', {}).get('name')
        static_math_digest = (source_name, old['harness']) == ('evoagentbench-reasoning-subset', 'miniagent')
        if digest_repair and (old['algorithm']['name']!='rrsi'
                              or not (old['harness']=='pi' or archived_codex_digest or archived_hermes_digest or static_math_digest)
                              or old['worker']['type']!='miniagent' or not re.fullmatch(r'worker-[0-9]{6}',digest_repair)):
            raise ValueError('Expected an RRSI digest from the native MiniAgent worker')
        editor_repair = binding.get('editor_rejection')
        searchqa_editor = editor_repair and old['harness'] == 'openclaw' and (
            old.get('source', {}).get('name'), old['algorithm']['name']
        ) == ('searchqa', 'modular_rsi')
        exported_editor = {
            ('triviaqa', 'arbor', 'opencode', 'worker-000006'): ('runtime/opencode_native/answers.py', 10, 11),
            ('searchqa', 'meta_harness', 'opencode', 'worker-000001'): ('runtime/opencode_native/guidance.py', 13, 16),
        }.get((old.get('source', {}).get('name'), old['algorithm']['name'], old['harness'], editor_repair))
        aime_meta_editor = (source_name, old['algorithm']['name'], old['harness'], editor_repair) == (
            'aime', 'meta_harness', 'opencode', 'worker-000001',
        )
        static_large_write = (old['algorithm']['name'] == 'modular_rsi' and archived_source is None and
                              (source_name, old['harness']) in {
                                  ('bbeh', 'miniagent'), ('triviaqa', 'hermes'), ('triviaqa', 'pi'),
                                  ('supergpqa', 'opencode'),
                              })
        if editor_repair and ((old['harness']!='miniagent' and archived_source is None
                               and not (searchqa_editor or exported_editor or aime_meta_editor or static_large_write))
                              or old['worker']['type']!='miniagent'
                              or not re.fullmatch(r'worker-[0-9]{6}', editor_repair)):
            raise ValueError('Expected a rejected native MiniAgent editor invocation')
        bfcl_digest = binding.get('bfcl_digest_prefix') is True and archived_source is not None and (
            old['source']['name'], old['algorithm']['name'], old['harness']) == ('bfcl', 'rrsi', 'pi')
        if not (final_only or skill_path or editor_repair or digest_repair or rrsi_digest or self.failed_candidate
                or getattr(archived_source, 'candidate_error', False)
                or terminal_worker
                or self.archived_claude_source or archived_codex_analysis or archived_mini_analysis
                or archived_mini_review or bfcl_digest or environment_review) and (
            old["algorithm"]["name"] != "modular_rsi"
            or old["harness"]
            not in (
                "pi",
                "hermes",
                "openclaw",
                "opencode",
            )
        ):
            raise ValueError("Unsupported invocation prefix for this native recipe")
        ledger = ledger_status(self.source / "provider-chat")
        rejected_worker_call = getattr(terminal_worker[1], "balance_rejected_call", None) if terminal_worker else None
        if (
            ledger["model"] != "deepseek-flash"
            or ledger["endpoint"] != "https://api.deepseek.com/chat/completions"
            or not ledger["calls"]
            or any(c["state"] != "success"
                   and not (editor_repair and c["state"] == "invalid_response"
                            and c["call_id"].rsplit("-", 1)[0] == editor_repair)
                   and not (c["state"] == "http_error" and c["call_id"] == rejected_worker_call)
                   for c in ledger["calls"])
        ):
            raise ValueError("Original official requests must all be settled")
        calls = Counter(c["call_id"].rsplit("-", 1)[0] for c in ledger["calls"])
        auxiliary = archived_source.auxiliary if archived_source is not None else ()
        if self.archived_claude_source or archived_codex_analysis or archived_codex_digest or archived_codex_editor:
            from trustrsi.deepseek_anthropic import MESSAGES_URL, validate_message
            from trustrsi.integrations.flashrsi.runtime.responses import DeepSeekResponsesProvider, validate_response
            from .provider_receipts import settled

            transport, endpoint, validate = (
                ("messages", MESSAGES_URL, validate_message) if self.archived_claude_source
                else ("responses", DeepSeekResponsesProvider.endpoint, validate_response)
            )
            source_label = "Claude Code" if self.archived_claude_source else "Codex"
            auxiliary = tuple(settled(self.source, transport, endpoint))
            if not auxiliary or any(role.startswith("source-") for role in calls):
                raise ValueError(f"Expected settled {source_label} source requests")
            for name, _, response, *_ in auxiliary:
                role, ordinal = name.rsplit("-", 1)
                if not re.fullmatch(r"source-[0-9]{6}", role) or ordinal != f"{calls[role] + 1:04d}":
                    raise ValueError(f"Noncontiguous {source_label} source requests")
                validate(response)
                calls[role] += 1
        auxiliary = (*auxiliary, *getattr(archived_source, "additional_auxiliary", ()))
        self.usage = dict(requests=len(ledger['calls'])+len(auxiliary),
                          input_tokens=ledger['accounted_input']+sum(row[3] for row in auxiliary),
                          output_tokens=ledger['accounted_output']+sum(row[4] for row in auxiliary))
        self.spent = settled_spend(self.source,self.usage['requests'])
        if inherited:
            self.usage = {name: count + inherited.usage[name] for name, count in self.usage.items()}
            self.spent += inherited.spent
        if skill_path:
            from .worker_path import SkillPathFeedback
            from trustrsi.integrations.flashrsi import native_adapter
            native_snapshot = native_adapter.snapshots.load_verified(self.source/'trust/initial.json')
            self.path_feedback = SkillPathFeedback(
                self.source, state.get("error", ""), native_snapshot.component_rules["skill"],
                allow_single_reflection=archived_source is not None and old["source"]["name"] == "alfworld",
            )
            if calls.pop('text-worker', 0) == 0:
                raise ValueError('Missing settled text worker calls')
        self.original_error = state.get("error", "")
        self.pending = {}
        inherited_locations = {}
        self.used = set()
        grouped = Counter()
        confirmed_source = False
        failed_invocation = self.failed_candidate.invocation if self.failed_candidate else None
        for path in sorted((self.source / "invocations").iterdir()):
            role, _, number = path.name.partition("-")
            grouped[role] += 1
            if role not in ("source", "worker") or number != f"{grouped[role]:06d}":
                raise ValueError("Unexpected or incomplete invocation sequence")
            if inherited and path.name in inherited.pending:
                hashes = inherited.pending[path.name]
                origin, location = inherited.original_location(path.name)
                witness = json.loads((path / "reused.json").read_bytes())
                result = json.loads((path / "result.json").read_bytes())
                original_result = json.loads((location / "result.json").read_bytes())
                if (calls.get(path.name) or witness != {"source": str(location), "hashes": hashes, "new_model_calls": 0}
                        or any(digest(location / name) != checksum for name, checksum in hashes.items())
                        or result["document"] != original_result["document"]):
                    raise ValueError("TriviaQA reused execution differs from the original receipt")
                self.pending[path.name] = hashes
                inherited_locations[path.name] = origin
                continue
            proc = json.loads((path / "process.json").read_bytes())
            confirm_paid = getattr(archived_source, 'confirm_paid_invocation', None)
            if role == "source" and confirm_paid is not None:
                confirm_paid(path, proc, calls.pop(path.name, 0))
                confirmed_source = True
                continue
            if (
                proc["returncode"]
                or proc.get("wire_errors")
                or (not calls[path.name] and path.name != failed_invocation)
                or proc["inference_calls"] != calls.pop(path.name, 0)
            ):
                raise ValueError(f"Incomplete provider evidence for {path.name}")
            if role == "source" and archived_source is not None:
                archived_source.confirm_invocation(path)
                continue
            self.pending[path.name] = {
                f: digest(path / f)
                for f in ("input.json", "result.json", "process.json")
            }
        if calls or not (self.pending or (skill_path and confirmed_source)):
            raise ValueError("Unmatched original call receipts")
        if inherited and set(inherited_locations) != set(inherited.pending):
            raise ValueError("TriviaQA omitted an inherited execution")

        self.original_names = frozenset(self.pending)
        self.legacy_modular_contract = True
        if old.get("worker", {}).get("output_format") == "modular_json_envelope":
            for name in sorted(k for k in self.pending if k.startswith("worker-")):
                archived = json.loads((self.source/"invocations"/name/"input.json").read_bytes())["prompt"]
                if archived.startswith(("[ModularRSI: analyze]", "[ModularRSI: review]")):
                    self.legacy_modular_contract = not archived.endswith(
                        "The decoded evidence must still match the source. The JSON is the sole authoritative payload.")
                    break
        if correction:
            invocation, rule = correction["invocation"], correction["rule"]
            expected_algorithm = "rrsi" if rrsi_digest else "modular_rsi"
            if (
                old["algorithm"]["name"] != expected_algorithm or old["worker"]["type"] != "miniagent"
                or (archived_source is not None and not (
                    office_review or archived_workbook_analysis or archived_environment_analysis))
                or (rule in ("missing_analysis_list_opening", "prefaced_json_analysis")
                    and not (archived_environment_analysis or archived_triviaqa_analysis))
                or (binding.get("extension") and not (
                    (self.archived_claude_source and binding["extension"].get("claude_background_notice"))
                    or binding["extension"].get("unbilled_editor_budget_stop") is True))
                or not grouped["worker"] or invocation != f"worker-{grouped['worker']:06d}"
                or final_only or (claude_review and not self.archived_claude_source)
                or (rule == "rrsi_digest_suffix" and not rrsi_digest)
                or (rule == "modular_analysis_envelope" and not (archived_codex_analysis or archived_environment_analysis))
                or (rule == "modular_repeated_empty_analysis" and not archived_mini_analysis)
                or (rule == "terminal_json_review" and not (archived_mini_review or archived_environment_analysis))
            ):
                raise ValueError("Only a witnessed terminal stateless worker reply may be corrected")
            from .worker_reply import SealedWorkerReply

            self.worker_reply = SealedWorkerReply.load(self.source, invocation, rule, self.original_error)

        self.extra, self.tails = inherited_locations, {}
        self.restored_turns = set()
        self.history = self.source
        self.image, self.upstream = image, upstream
        if terminal_worker:
            invocation, tail = terminal_worker
            if invocation != f"worker-{grouped['worker']:06d}" or invocation not in self.pending:
                raise ValueError("Only the witnessed terminal worker invocation may be retried")
            self.tails[invocation] = tail
        elif editor_repair:
            if editor_repair != f"worker-{grouped['worker']:06d}":
                raise ValueError('Only the terminal rejected editor may continue')
            last=self.source/'invocations'/editor_repair
            states=[row['state'] for row in ledger['calls'] if row['call_id'].rsplit('-',1)[0]==editor_repair]
            additions = getattr(archived_source, 'editor_checkpoint_additions', {}).get(editor_repair)
            editor_inputs = json.loads((last/'input.json').read_bytes())
            history = getattr(archived_source, 'editor_checkpoint_history', ())
            meta_parent = None
            if exported_editor:
                from .editor_tail import verify_added_editor_file

                file, write_turn, rejected_turn = exported_editor
                additions = verify_added_editor_file(self.source, editor_repair,
                    file, write_turn=write_turn, rejected_turn=rejected_turn)
            if aime_meta_editor:
                from .editor_tail import verify_edited_checkpoint

                verify_edited_checkpoint(self.source, editor_repair,
                    {'AGENTS.md': 12, 'SOUL.md': 12, 'config.yaml': 14}, rejected_turn=15)
            if old['algorithm']['name'] == 'meta_harness' and (exported_editor or aime_meta_editor):
                (root,) = set(re.findall(r'`(history-[a-z0-9_]+)/index\.json`', editor_inputs['prompt']))
                history = tuple(path for path in editor_inputs['edit_inputs'] if path.startswith(root + '/'))
                baseline = self.source/'trust/native/trajectories/00001-baseline.json'
                meta_parent = json.loads(baseline.read_bytes())['snapshot_id']
            tail = EditorTail(self.source, editor_repair, editor_inputs,
                json.loads((last/'result.json').read_bytes())['document'], states,
                sealed_checkout=archived_source is not None or bool(additions) or aime_meta_editor,
                allow_truncated=archived_source is not None or static_large_write,
                allowed_additions=additions, normalized_history=history)
            if static_large_write:
                tail.withhold_full_file_writes()
                self.compact_new_edits = True
            if meta_parent is not None:
                tail.meta_history_parent = meta_parent
            self.tails[editor_repair] = tail
        elif digest_repair:
            from .final_answer import DigestEvidenceCorrection
            if digest_repair != f"worker-{grouped['worker']:06d}":
                raise ValueError('Only the terminal rejected RRSI digest may continue')
            self.tails[digest_repair]=DigestEvidenceCorrection(self.source,digest_repair,self.original_error)
        elif final_only:
            from .final_answer import AnalysisFinalAnswer, EditorFinalAnswer
            terminal = f"worker-{grouped['worker']:06d}"
            count = sum(
                c["call_id"].startswith(terminal + "-") for c in ledger["calls"]
            )
            finalizer = AnalysisFinalAnswer if old["algorithm"]["name"] == "modular_rsi" else EditorFinalAnswer
            self.tails[terminal] = finalizer(self.source, terminal, count)
            if finalizer is AnalysisFinalAnswer:
                if binding.get("failed_final_attempt"):
                    attempt = binding["failed_final_attempt"]
                    prior = Path(attempt["directory"]).resolve()
                    plan = json.loads((prior/"manifest.json").read_bytes())
                    expected = {k:v for k,v in binding.items() if k not in ("failed_final_attempt", "extension")}
                    if (digest(prior/"manifest.json") != attempt["manifest_sha256"]
                            or plan.get("invocation_prefix") != expected or plan["runs_formal_eval"]
                            or json.loads((prior/"status.json").read_bytes())["status"] != "failed"
                            or (prior/"trust/selection.json").exists()
                            or list(prior.glob("provider-*/*.sqlite3")) != [prior/"provider-chat/deepseek-debug.sqlite3"]):
                        raise ValueError("Unrelated final-answer retry")
                    retry = ledger_status(prior/"provider-chat")
                    if (retry["model"] != ledger["model"] or retry["endpoint"] != ledger["endpoint"]
                            or len(retry["calls"]) != 1 or retry["calls"][0]["state"] != "success"
                            or retry["calls"][0]["call_id"] != terminal + "-0001"):
                        raise ValueError("Unexpected billed final-answer retry")
                    self.usage['requests'] += 1
                    self.usage['input_tokens'] += retry['accounted_input']
                    self.usage['output_tokens'] += retry['accounted_output']
                    self.spent += settled_spend(prior, 1)
        if binding.get("extension"):
            extend_prefix(self, binding["extension"], recipe, archived_source=archived_source)

    @property
    def replaying_original(self):
        return not self.original_names.isdisjoint(self.pending)

    def replaying_legacy_worker_retry(self):
        return getattr(self, '_legacy_worker_retry_without_reason', False) and self.replaying_original

    def original_editor_instruction(self, name):
        if name not in self.pending:
            from trustrsi.legacy.native_entry import EDIT_LIMITS
            return EDIT_LIMITS
        _, original = self.original_location(name)
        path = original / "input.json"
        if digest(path) != self.pending[name]["input.json"]:
            raise ValueError("Editor input changed")
        return json.loads(path.read_bytes()).get("editor_constraints")

    def original_compact_editor(self, name):
        if name not in self.pending:
            return False
        _, path = self.original_location(name)
        inputs = path / "input.json"
        if digest(inputs) != self.pending[name]["input.json"]:
            raise ValueError("Archived editor input changed")
        return json.loads(inputs.read_bytes()).get("compact_editor_tools") is True

    def verify_history(self, trust):
        """The original events must form an exact prefix of the new native history."""
        if self.pending or (getattr(self,'path_feedback',None) and not self.path_feedback.corrected):
            raise ValueError("Unconsumed source execution receipts")
        original = self.history / "trust/events.json"
        received = json.loads(original.read_bytes())
        if getattr(self, "history_event_count", None) is not None:
            received = received[:self.history_event_count]
        current = json.loads((trust / "events.json").read_bytes())
        if not received or current[: len(received)] != received:
            raise ValueError("Native history diverged from the recorded source events")
        write_json(
            trust / "continued-prefix.json",
            {
                "source": str(self.source),
                "original_events_sha256": digest(original),
                "replayed_events": len(received),
                "reused_invocations": len(self.used),
            },
        )

    def remaining_budget(self, budget):
        return replace(budget, **{k: getattr(budget, k)-v for k,v in self.usage.items()})

    def original_location(self, name):
        origin = self.extra.get(name, self.source)
        return origin, origin / "invocations" / name

    def take(self, output, payload):
        """Return an authenticated native document or allow a genuinely new call."""
        if output.name in self.used or output.name in self.restored_turns:
            raise ValueError(f"Repeated original invocation: {output.name}")
        hashes = self.pending.get(output.name)
        if hashes is None:
            if self.pending:
                raise ValueError(
                    f"Native execution diverged before the prefix ended at {output.name}"
                )
            return None
        origin, original = self.original_location(output.name)
        if any(digest(original / f) != checksum for f, checksum in hashes.items()):
            raise ValueError(
                f"Original invocation changed during replay: {output.name}"
            )
        source_input = json.loads((original / "input.json").read_bytes())
        result = json.loads((original / "result.json").read_bytes())
        if signature(source_input) != result["input_sha256"]:
            raise ValueError("Original result does not match its request")
        # Native sessions create their seed under their own output directory.
        # Snapshot ID and edit inputs remain part of the exact input comparison.
        role_dir = "worker-seed" if output.name.startswith("worker-") else "seed"
        if (
            Path(source_input["config"]["source_dir"]).resolve() != origin / role_dir
            or Path(payload["config"]["source_dir"]).resolve()
            != output.parents[1] / role_dir
        ):
            raise ValueError("Unexpected native seed location")
        compare = {
            **payload,
            "config": {
                **payload["config"],
                "source_dir": source_input["config"]["source_dir"],
            },
        }
        aliases = {}
        history_hashes = {}
        tail = self.tails.get(output.name)
        if payload.get("editing") and source_input["prompt"] != payload["prompt"]:
            failure = getattr(self, "failed_candidate", None)
            history_parent = failure.meta_history_parent if failure else getattr(tail, "meta_history_parent", None)
            if history_parent:
                from .editor_tail import rebase_single_snapshot_history

                aliases, history_hashes = rebase_single_snapshot_history(
                    source_input, payload, history_parent, origin, output.parents[1].resolve())
            else:
                aliases = reference_aliases(source_input["prompt"], payload["prompt"])
            source_input["prompt"] = relocate(source_input["prompt"], aliases)
            source_input["edit_inputs"] = {
                relocate(k, aliases): v for k, v in source_input["edit_inputs"].items()
            }
        if signature(compare) != signature(source_input):
            fields = sorted(
                k
                for k in set(compare) | set(source_input)
                if compare.get(k) != source_input.get(k)
            )
            raise ValueError(f"Original {output.name} inputs differ in {fields}")
        document = result["document"]
        if tail is not None:
            if len(self.pending) != 1:
                raise ValueError("Unexpected execution after the interrupted editor")
            tail.aliases = aliases
            if history_hashes:
                tail.history_hashes = history_hashes
            self.restored_turns.add(output.name)
            del self.pending[output.name]
            return None
        if aliases:
            document = {
                **document,
                "edited_files": {
                    relocate(k, aliases): v for k, v in document["edited_files"].items()
                },
            }
        for path, (old_hash, new_hash) in history_hashes.items():
            exported = document["edited_files"][path]
            if exported.get("unchanged_sha256") != old_hash:
                raise ValueError("The proposer changed archived Meta-Harness history")
            exported["unchanged_sha256"] = new_hash

        failure = getattr(self, "failed_candidate", None)
        if not (failure and output.name == failure.invocation) and document.get(
            "status", document.get("native_result", {}).get("stop_reason")
        ) not in ("finished", "completed"):
            raise ValueError("Original execution did not finish")
        repair = getattr(self, "worker_reply", None)
        if repair and output.name == repair.invocation:
            document, witness = repair.repair(document)
            write_json(output / "worker-reply-normalization.json", witness)
        write_json(output / "input.json", payload)
        write_json(
            output / "result.json",
            {"input_sha256": signature(payload), "document": document},
        )
        write_json(
            output / "reused.json",
            {"source": str(original), "hashes": hashes, "new_model_calls": 0},
        )
        self.used.add(output.name)
        del self.pending[output.name]
        return document
