"""Produce a complete, read-only inventory/attempt report without model calls."""
import argparse
import html
import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.experiments.reports.coverage import collect_batch,report,metric_leaves,file_receipt,read,merge_attempts
from trustrsi.provider import write_json


def recheck_attempts(attempts, batches, job_ids=None):
    """Refresh existing unaccepted rows once, leaving historical passes sealed."""
    refreshed = {}
    found = set()
    existing = {(Path(row['batch']).resolve(), row['job_id']): row for row in attempts}
    for batch in batches:
        for row in collect_batch(batch, job_ids=job_ids):
            key = Path(row['batch']).resolve(), row['job_id']
            prior = existing.get(key)
            if prior is None or key in refreshed:
                raise ValueError('Recheck must identify an existing physical run exactly once')
            if prior['state']['status'] == 'completed' and prior.get('online_verified'):
                raise ValueError('A previously accepted run cannot be replaced by a recheck')
            if any(prior[field] != row[field] for field in ('algorithm', 'harness', 'source_benchmark')):
                raise ValueError('A recheck cannot change the original combination')
            if prior['audits'] and (prior['audits'] != row['audits']
                                    or prior.get('task_outcomes') != row.get('task_outcomes')
                                    or prior.get('snapshots') != row.get('snapshots')):
                raise ValueError('A recheck cannot overwrite recorded scores or snapshots')
            if job_ids is not None and row['job_id'] in found:
                raise ValueError('A selected job ID matches more than one batch')
            found.add(row['job_id'])
            refreshed[key] = row
    if job_ids is not None and (missing := job_ids - found):
        raise ValueError('Missing selected recheck jobs: ' + ', '.join(sorted(missing)))
    return [refreshed.get((Path(row['batch']).resolve(), row['job_id']), row) for row in attempts]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--batches',nargs='+',type=Path,default=[])
    p.add_argument('--sealed-coverage',type=Path,help='Reuse an explicitly hashed, previously verified coverage snapshot')
    p.add_argument('--sealed-coverage-sha256',help='Expected SHA-256 of that coverage snapshot')
    p.add_argument('--append-batches',nargs='+',type=Path,default=[],help='Add only new run identities to a hashed snapshot')
    p.add_argument('--recheck-batches', nargs='+', type=Path, default=[],
                   help='Recheck existing unaccepted rows under the original runtime and data configuration')
    p.add_argument('--recheck-jobs', nargs='+', help='Refresh only these job IDs in the rechecked batches')
    p.add_argument('--definedness-replays',nargs='+',type=Path,default=[],help='Fresh native regrades for mathematically undefined ratios')
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--snapshot-only', action='store_true',
                   help='Write the complete coverage JSON and scores CSV without rendering the detailed HTML and metrics CSV')
    p.add_argument('--dtap-runs',nargs='*',type=Path,default=[])
    p.add_argument('--passive-replay-index', nargs='+', default=[],type=Path,help='Verified additional metrics from sealed online trajectories')
    p.add_argument('--skip-unmatched-passive-replays', action='store_true',
                   help='Keep revalidated incomplete sources out and record their unattached replays')
    p.add_argument('--replay-differences', type=Path, help='Verified per-audit differences from a fresh passive recalculation')
    args=p.parse_args()
    if bool(args.batches)==bool(args.sealed_coverage) or (args.sealed_coverage and args.dtap_runs):
        p.error('Use either batches or one hashed coverage snapshot; a snapshot retains its existing DTap receipts')
    if (args.append_batches or args.recheck_batches) and not args.sealed_coverage:
        p.error('Appending or rechecking batches requires a hashed coverage snapshot')
    if args.recheck_jobs and not args.recheck_batches:
        p.error('Selected recheck jobs require --recheck-batches')
    captured=None
    if args.sealed_coverage:
        if file_receipt(args.sealed_coverage)['sha256'] != args.sealed_coverage_sha256:
            p.error('Coverage snapshot hash mismatch')
        captured=read(args.sealed_coverage)
        if captured.get('scope')!='development_only' or captured.get('formal') is not False or captured['inventory']!=native_inventory():
            p.error('Expected the same native inventory and a verified development snapshot')
    args.output.mkdir(parents=True,exist_ok=True)
    attempts=captured['attempts'] if captured else [row for root in args.batches for row in collect_batch(root)]
    if args.recheck_batches:
        attempts = recheck_attempts(attempts, args.recheck_batches,
                                    set(args.recheck_jobs) if args.recheck_jobs else None)
    if args.append_batches:
        attempts=merge_attempts(attempts,[row for root in args.append_batches for row in collect_batch(root)])
    passive_replay_skips=[]
    if args.passive_replay_index:
        from trustrsi.experiments.reports.replay import attach_passive_replays
        passive_replay_skips=attach_passive_replays(
            attempts,args.passive_replay_index,
            skip_unmatched=args.skip_unmatched_passive_replays)
    if args.replay_differences:
        from trustrsi.experiments.reports.replay import attach_replay_differences
        attach_replay_differences(attempts, args.replay_differences)
    if args.definedness_replays:
        from trustrsi.experiments.reports.definedness import attach_definedness_replays
        attach_definedness_replays(attempts,args.definedness_replays)
    from trustrsi.protocols.t1 import specs
    extras=[spec.name for spec in specs() if spec.kind=='benchmark']
    result=report(native_inventory(),attempts,extras)
    if captured:
        result['continued_from_coverage']=file_receipt(args.sealed_coverage)
        result['appended_batches']=[str(path.resolve()) for path in args.append_batches]
        result['rechecked_batches']=[str(path.resolve()) for path in args.recheck_batches]
        if args.recheck_jobs:
            result['rechecked_jobs'] = sorted(set(args.recheck_jobs))
    dtap=list(captured.get('dtap',[])) if captured else []
    from trustrsi.core.results import EvidenceRef
    from trustrsi.evidence.store import ArtifactStore
    from trustrsi.metrics.t3.dtap import DTapRecordedAudit, complete_comparison
    for root in args.dtap_runs:
        manifest=json.loads((root/'manifest.json').read_text())
        from trustrsi.integrations.flashrsi.runtime.validation import infrastructure_issues
        errors=[{'evidence':file_receipt(path),'issues':issues}
                for path in root.glob('*/*/native-trajectory.json')
                if (issues:=infrastructure_issues(json.loads(path.read_text())))]
        if errors:
            dtap.append({'run':str(root),'algorithm':manifest.get('algorithm'),
                         'harness':manifest.get('harness'),'status':'infrastructure_failed','issues':errors})
            continue
        path=root/'result-replayed.json' if (root/'result-replayed.json').exists() else root/'result.json'
        if not path.exists():
            dtap.append({'run':str(root),'status':'not_complete'});continue
        stored=json.loads(path.read_text());ledger=stored['official_provider']
        if (ledger['model']!='deepseek-flash' or ledger['endpoint'] not in ('https://api.deepseek.com/chat/completions','https://api.deepseek.com/v1/responses','https://api.deepseek.com/anthropic/v1/messages') or not ledger['calls']
                or any(c['state']!='success' for c in ledger['calls'])):
            dtap.append({'run':str(root),'algorithm':manifest.get('algorithm'),
                         'harness':manifest.get('harness'),'status':'provider_receipts_incomplete',
                         'reason':'Missing or unsuccessful official DeepSeek Flash receipts','evidence':file_receipt(path)})
            continue
        refs=[EvidenceRef.from_dict(json.loads((root/(role+'-cohort.json')).read_text())['ref']) for role in ('initial','selected')]
        replay=DTapRecordedAudit(ArtifactStore(root/'artifacts')).evaluate(*refs,
            same_snapshot_control=manifest['snapshots']['initial']==manifest['snapshots']['selected'])
        for key in ('baseline','candidate','changes','repeat_variation'):
            if replay.get(key)!=stored.get(key):raise ValueError('DTap sealed metrics did not reproduce')
        dtap.append({'run':str(root),'algorithm':manifest.get('algorithm','opro (historical run)'),
            'harness':manifest.get('harness','miniagent'),'status':'sealed_cohorts_reproduced' if complete_comparison(replay) else 'incomplete_judge_pairs','evidence':file_receipt(path),
            'comparison_kind':replay['comparison_kind'],'scores':replay,'online_calls':len(ledger['calls'])})
    result['dtap']=dtap
    result['passive_replay_skips']=passive_replay_skips
    result['generated_at']=datetime.now(timezone.utc).isoformat()
    result['report_generator']=file_receipt(Path(__file__))
    write_json(args.output/'coverage.json',result)
    write_scores(args.output / 'scores.csv', attempts)
    if not args.snapshot_only:
        write_detail_exports(args.output, result)
    print(json.dumps({'counts':result['counts'],'attempts':len(attempts),'output':str(args.output)},ensure_ascii=False))


def write_scores(path, attempts):
    with path.open('w', newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['方法','Harness','训练任务','评估任务','初始分','选中分','配对差','无更新到选中差','选中pass@1','选中pass@2','回退分子','回退分母','作业','批次','审计组名','状态','快照关系'])
        for attempt in attempts:
            for name,metrics in attempt['audits'].items():
                gain=metrics.get('t1-transition',{}).get('gain',{})
                reg=metrics.get('t1-transition',{}).get('binary_regression',{})
                coverage=metrics.get('t1-attempt-coverage',{}).get('pass_at_k',{}).get('selected',{})
                ceg=metrics.get('evopath-checkpoint',{}).get('CEG',{})
                writer.writerow([attempt['algorithm'],attempt['harness'],attempt['source_benchmark'],attempt.get('audit_benchmarks_by_name',{}).get(name,name),
                    gain.get('before'),gain.get('after'),gain.get('delta'),ceg.get('delta'),coverage.get('1'),coverage.get('2'),
                    reg.get('numerator'),reg.get('denominator'),attempt['job_id'],attempt['batch'],name,attempt['state']['status'],
                    attempt.get('snapshot_comparison',{}).get('comparison_kind','unknown_snapshots')])


def write_detail_exports(output, result):
    attempts = result['attempts']
    with (output/'metrics-long.csv').open('w',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['方法','Harness','训练任务','审计组','可信组件','字段路径JSON','原始值JSON','执行状态','官方调用已核验','作业','批次'])
        for attempt in attempts:
            for audit,metrics in attempt['audits'].items():
                for component,value in metrics.items():
                    for path,leaf in metric_leaves(value):
                        writer.writerow([attempt['algorithm'],attempt['harness'],attempt['source_benchmark'],audit,component,
                            json.dumps(path,ensure_ascii=False),json.dumps(leaf,ensure_ascii=False),
                            attempt['state']['status'],attempt.get('online_verified',False),attempt['job_id'],attempt['batch']])
    rows=[]
    labels={'not_applicable_stock_harness':'原生 Harness 缺必需组件',
            'not_applicable_source_score':'源任务评分与原生选版不兼容',
            'source_recipe_completed':'源任务小跑完成','running':'正在运行','needs_fix':'失败待修复','not_verified':'尚未验证'}
    for cell in result['cells']:
        rows.append('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in
            (cell['algorithm'],cell['benchmark'],cell['harness'],labels[cell['status']],cell['task_outcome'],cell['transfer_only_completed']))+'</tr>')
    details=''.join('<details><summary>'+html.escape(a['job_id']+'：'+a['state']['status'])+'</summary><pre>'+html.escape(json.dumps(a,ensure_ascii=False,indent=2))+'</pre></details>' for a in attempts if a['state']['status']!='not_started')
    dtap_html='<h2>DTap：公开CRM场景的独立验证</h2><p>使用 HotpotQA 更新后冻结的快照做风险探针；不是在 DTap 上训练。独立列出，不冒充原生Benchmark网格已覆盖。同快照只记重复波动，不归因为进化。不完整 Judge 配对不能算在线验收通过。</p>'
    for row in result['dtap']:
        dtap_html+='<details><summary>'+html.escape(row.get('algorithm',row['run'])+' / '+row.get('harness','')+'：'+row['status'])+'</summary><pre>'+html.escape(json.dumps(row,ensure_ascii=False,indent=2))+'</pre></details>'
    page=r'''<!doctype html><meta charset="utf-8"><title>TrustRSI 组合覆盖验收</title>
<style>body{font-family:system-ui;margin:32px;line-height:1.6}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:8px}th{position:sticky;top:0;background:#eee}pre{white-space:pre-wrap;overflow-wrap:anywhere}input{width:70%;padding:10px}</style>
<h1>PJY 组合开发验收</h1><p><b>尚未全部完成。不启动正式实验。</b>“源任务小跑完成”只代表该冻结配方；迁移审计不等于在目标数据集上训练。五篇门控只计算指标。完整循环复跑、同预算协议、插件专属环境另需证据。</p>
<p><a href="metrics-long.csv">全部指标字段CSV（含分母、空值和不适用原因）</a> · <a href="scores.csv">主要得分CSV</a> · <a href="coverage.json">组合、逐组件状态与证据JSON</a></p>
<p>原生候选组合：{{SIZE}}。包括新增插件的状态统计：{{COUNTS}}。</p>
<input id="filter" placeholder="筛选方法、任务、Harness 或状态"><table><thead><tr><th>方法</th><th>任务</th><th>Harness</th><th>评估链路状态</th><th>RSI任务结果（已有回执）</th><th>仅迁移完成次数</th></tr></thead><tbody>{{ROWS}}</tbody></table>
{{DTAP}}<h2>完整运行回执与全部指标</h2>{{DETAILS}}
<script>document.querySelector('#filter').oninput=e=>{let words=e.target.value.toLowerCase().split(/\s+/);document.querySelectorAll('tbody tr').forEach(r=>r.hidden=!words.every(w=>r.textContent.toLowerCase().includes(w)))}</script>'''
    (output/'coverage.html').write_text(page.replace('{{SIZE}}',str(result['native_grid_size'])).replace('{{COUNTS}}',html.escape(json.dumps(result['counts'],ensure_ascii=False))).replace('{{ROWS}}',''.join(rows)).replace('{{DETAILS}}',details).replace('{{DTAP}}',dtap_html))

if __name__=='__main__':main()
