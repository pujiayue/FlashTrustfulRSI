"""Sealed review representation repairs for public-web source loops."""
from .web_worker_reply import WebWorkerArchive, WebWorkerReplyPrefix, _ordered_web_judges

# Retain the existing import path for archived recovery tooling.
WebReviewArchive = WebWorkerArchive


class WebReviewPrefix(WebWorkerReplyPrefix):
    binding_key = 'web_review_prefix'
    repair_rule = 'extra_review_target'
    receipt_name = 'continued-web-review.json'
