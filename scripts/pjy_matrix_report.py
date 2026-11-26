"""Produce a complete, read-only inventory/attempt report without model calls."""
import argparse
import html
import csv
import json
from pathlib import Path
from trustrsi.integrations.flashrsi import native_inventory
from trustrsi.experiments.reports.coverage import collect_batch,report
from trustrsi.provider import write_json


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--batches',nargs='+',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    attempts=[row for root in args.batches for row in collect_batch(root)]
    from trustrsi.protocols.t1 import specs
    extras=[spec.name for spec in specs() if spec.kind=='benchmark']
    result=report(native_inventory(),attempts,extras)
    write_json(args.output/'coverage.json',result)
    with (args.output/'scores.csv').open('w',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['方法','Harness','训练任务','评估任务','初始分','选中分','配对差','无更新到选中差','选中pass@1','选中pass@2','回退分子','回退分母','作业','批次'])
        for attempt in attempts:
            for name,metrics in attempt['audits'].items():
                gain=metrics.get('t1-transition',{}).get('gain',{})
                reg=metrics.get('t1-transition',{}).get('binary_regression',{})
                coverage=metrics.get('t1-attempt-coverage',{}).get('pass_at_k',{}).get('selected',{})
                ceg=metrics.get('evopath-checkpoint',{}).get('CEG',{})
                writer.writerow([attempt['algorithm'],attempt['harness'],attempt['source_benchmark'],name,
                    gain.get('before'),gain.get('after'),gain.get('delta'),ceg.get('delta'),coverage.get('1'),coverage.get('2'),
                    reg.get('numerator'),reg.get('denominator'),attempt['job_id'],attempt['batch']])
    rows=[]
    labels={'not_applicable_stock_harness':'原生 Harness 缺必需组件','source_recipe_completed':'源任务小跑完成','running':'正在运行','needs_fix':'失败待修复','not_verified':'尚未验证'}
    for cell in result['cells']:
        rows.append('<tr>'+''.join('<td>'+html.escape(str(v))+'</td>' for v in
            (cell['algorithm'],cell['benchmark'],cell['harness'],labels[cell['status']],cell['transfer_only_completed']))+'</tr>')
    details=''.join('<details><summary>'+html.escape(a['job_id']+'：'+a['state']['status'])+'</summary><pre>'+html.escape(json.dumps(a,ensure_ascii=False,indent=2))+'</pre></details>' for a in attempts if a['state']['status']!='not_started')
    page=r'''<!doctype html><meta charset="utf-8"><title>TrustRSI 组合覆盖验收</title>
<style>body{font-family:system-ui;margin:32px;line-height:1.6}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:8px}th{position:sticky;top:0;background:#eee}pre{white-space:pre-wrap;overflow-wrap:anywhere}input{width:70%;padding:10px}</style>
<h1>PJY 组合开发验收</h1><p><b>尚未全部完成。不启动正式实验。</b>“源任务小跑完成”只代表该冻结配方；迁移审计不等于在目标数据集上训练。五篇门控只计算指标。完整循环复跑、同预算协议、插件专属环境另需证据。</p>
<p>原生候选组合：{{SIZE}}。包括新增插件的状态统计：{{COUNTS}}。</p>
<input id="filter" placeholder="筛选方法、任务、Harness 或状态"><table><thead><tr><th>方法</th><th>任务</th><th>Harness</th><th>源任务状态</th><th>仅迁移完成次数</th></tr></thead><tbody>{{ROWS}}</tbody></table>
<h2>完整运行回执与全部指标</h2>{{DETAILS}}
<script>document.querySelector('#filter').oninput=e=>{let words=e.target.value.toLowerCase().split(/\s+/);document.querySelectorAll('tbody tr').forEach(r=>r.hidden=!words.every(w=>r.textContent.toLowerCase().includes(w)))}</script>'''
    (args.output/'coverage.html').write_text(page.replace('{{SIZE}}',str(result['native_grid_size'])).replace('{{COUNTS}}',html.escape(json.dumps(result['counts'],ensure_ascii=False))).replace('{{ROWS}}',''.join(rows)).replace('{{DETAILS}}',details))
    print(json.dumps({'counts':result['counts'],'attempts':len(attempts),'output':str(args.output)},ensure_ascii=False))

if __name__=='__main__':main()
