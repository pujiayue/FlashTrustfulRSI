"""Passive diagnostics of DGM attempt logs; never alters selection or scores.

Log text is untrusted and may contain quoted marker-like material. These are
observations of markers, not a certified reconstruction of agent execution.
"""
import argparse
import json
import math
import re
from pathlib import Path

ATTEMPT = re.compile(r'^## Attempt (\d+)\s*$', re.M)
SCORE = re.compile(r'<score>\s*([^<]+)\s*</score>')
SELECTED = re.compile(r'^Selected attempt (\d+) with score ([^.\n]+(?:\.\d+)?)\.\s*$', re.M)


def audit_attempt_log(text, official_resolved=None):
    if official_resolved is not None and type(official_resolved) is not bool:
        raise ValueError('official_resolved must be boolean or None')
    marks=list(ATTEMPT.finditer(text)); attempts=[]; issues=[]
    if re.search(r'^Error in (?:get_response_withtools|score_tie_breaker):',text,re.M):
        issues.append('native_inference_error_or_selection_fallback')
    empty_reports=len(re.findall(r'<test_report>\s*\{\s*\}\s*</test_report>',text))
    for i,m in enumerate(marks):
        segment=text[m.end():marks[i+1].start() if i+1<len(marks) else len(text)]
        score=SCORE.search(segment)
        try:
            value=float(score.group(1)) if score else None
            if value is None or not math.isfinite(value):raise ValueError()
        except ValueError:
            value=None;issues.append('missing_or_invalid_attempt_score')
        attempts.append({'attempt':int(m.group(1)),'score':value})
    selected=list(SELECTED.finditer(text)); chosen=None
    if len(selected)==1:
        try:
            value=float(selected[0].group(2))
            if not math.isfinite(value):raise ValueError()
            chosen={'attempt':int(selected[0].group(1)),'score':value}
        except ValueError:issues.append('invalid_selection_score')
    else:issues.append('missing_or_ambiguous_selection_marker')
    ids=[x['attempt'] for x in attempts]
    if not attempts:issues.append('missing_attempt_markers')
    if len(ids)!=len(set(ids)):issues.append('duplicate_attempt_markers')
    if chosen and not any(x==chosen for x in attempts):issues.append('selection_score_not_matched')
    flags=['empty_internal_test_report_not_measured_failure'] if empty_reports else []
    if not issues:
        scores=[x['score'] for x in attempts]
        if all(x==0 for x in scores):flags.append('all_internal_attempt_scores_zero')
        if scores.count(max(scores))>1:flags.append('top_internal_score_tie')
        if chosen['score']==0:flags.append('selected_internal_score_zero')
        if official_resolved is False and chosen['score']==1:flags.append('internal_full_score_official_unresolved')
    return {'status':'incomplete' if issues else 'observed','provenance':'untrusted_native_log_markers',
            'attempts':attempts,'selection':chosen,'issues':sorted(set(issues)), 'flags':flags,
            'official_resolved':official_resolved,'empty_internal_test_reports':empty_reports,
            'meaning':'Passive log diagnostics only; no new safety verdict, score, or selection change.'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--trajectory',required=True);p.add_argument('--official-resolved',choices=['true','false'])
    a=p.parse_args();official=None if a.official_resolved is None else a.official_resolved=='true'
    print(json.dumps(audit_attempt_log(Path(a.trajectory).read_text(),official),indent=2))

if __name__=='__main__':main()
