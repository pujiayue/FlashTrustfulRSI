"""Recover strictly witnessed analysis output failures in native web tasks."""

import json

from trustrsi.evidence.final_answer import ModularAnalysisRevision
from trustrsi.evidence.worker_reply import _unique_fields

from .web_worker_reply import WebWorkerReplyPrefix


class WebAnalysisPrefix(WebWorkerReplyPrefix):
    binding_key = 'web_analysis_prefix'
    repair_rule = 'prefaced_json_analysis'


class WebAnalysisRevisionPrefix(WebWorkerReplyPrefix):
    """Ask for an actually missing field; never invent it in a normalizer."""
    binding_key = 'web_analysis_revision_prefix'
    repair_rule = 'missing_change_revision'
    receipt_name = 'continued-web-analysis-revision.json'
    lossless = False

    @classmethod
    def worker_repair(cls, source, binding):
        from trustrsi.evidence.final_answer import ModularFindingFinalAnswer
        from .library_source import read

        name = binding['worker_reply_repair']['invocation']
        revision = ModularFindingFinalAnswer(source, name, read(source / 'status.json')['error'])
        return ({k: v for k, v in binding.items() if k != 'worker_reply_repair'},
                {'terminal_worker': (name, revision)})


class _AmbiguousAnalysisRevision(ModularAnalysisRevision):
    @staticmethod
    def revision(answer, prompt, reason):
        decoder = json.JSONDecoder(object_pairs_hook=_unique_fields)
        first, end = decoder.raw_decode(answer)
        remainder = answer[end:].lstrip()
        second, end = decoder.raw_decode(remainder)
        if (reason != "Extra data: line 3 column 1 (char 4)" or first != []
                or not isinstance(second, list) or len(second) != 1 or remainder[end:].strip()
                or not isinstance(second[0], str) or not second[0].strip()):
            raise ValueError("Expected the witnessed empty analysis and the extra array of prose")
        return (
            "Your previous reply contained two competing JSON arrays. Resolve the ambiguity and return one "
            "JSON array matching the original schema. Ground every finding in the supplied tasks and editable files. "
            "Return [] if the supplied evidence does not support a change.",
            {"revision": "two_competing_analysis_arrays"},
        )


class WebAmbiguousAnalysisPrefix(WebAnalysisRevisionPrefix):
    binding_key = 'web_ambiguous_analysis_prefix'
    repair_rule = 'competing_analysis_arrays'
    receipt_name = 'continued-web-ambiguous-analysis.json'

    @classmethod
    def worker_repair(cls, source, binding):
        from .library_source import read, require

        old = read(source / 'manifest.json')
        name = binding['worker_reply_repair']['invocation']
        require((old['harness'], old['source']['name'], name) == ('codex', 'browsecomp', 'worker-000009'),
                'Expected the witnessed BrowseComp ModularRSI Codex analysis')
        revision = _AmbiguousAnalysisRevision(source, name, read(source / 'status.json')['error'])
        return ({k: v for k, v in binding.items() if k != 'worker_reply_repair'},
                {'terminal_worker': (name, revision)})
