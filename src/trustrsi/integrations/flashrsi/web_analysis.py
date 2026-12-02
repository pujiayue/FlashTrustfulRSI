"""Remove a prose preface from one complete, valid native analysis payload."""
from .web_worker_reply import WebWorkerReplyPrefix


class WebAnalysisPrefix(WebWorkerReplyPrefix):
    binding_key = 'web_analysis_prefix'
    repair_rule = 'prefaced_json_analysis'
