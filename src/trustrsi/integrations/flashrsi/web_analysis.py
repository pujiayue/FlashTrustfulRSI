"""Remove a prose preface from one complete, valid native analysis payload."""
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
