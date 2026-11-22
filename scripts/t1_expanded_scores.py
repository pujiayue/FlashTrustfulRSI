"""Render the expanded T1 development score table from verified run artifacts."""

import argparse
from collections import Counter
from pathlib import Path

from t1_live_report import build
from flashtrustfulrsi.provider import write_json


def value(number):
    if number is None:
        return '—'
    return f'{number:.4f}'.rstrip('0').rstrip('.') if isinstance(number, float) else str(number)


def scores(audit, role):
    row = next(item for item in audit['native_scores'] if item['role'] == role and item['repetition'] == 1)
    return '/'.join(value(score) for score in row['scores'].values())


def render(report, manifest, methods):
    names = {'hotpot': 'HotpotQA', 'musique': 'MuSiQue', 'aime': 'AIME 2025'}
    lines = ['# T1 扩大开发验收', '',
             f"模型 `{report['model']}`。每套题库 {len(manifest['holdout_ids']['hotpot'])} 道固定留出题。"
             'QA 原生分数按 EM/F1，AIME 使用整数准确率。主分取每个版本第一次完整作答，覆盖指标使用每个版本两次独立尝试。', '']
    lines += ['| 方法与作业 | Benchmark | 初始 | 选中 | 无更新 | 涨分 | CEG/迁移差 | 冻结范围 | 退步率（次数/分母） | pass@1 前后 | pass@2 前后 | 检查点 CEG | 同预算差 |',
              '|---|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---:|']
    by_benchmark = {label: Counter() for label in names}
    final_changes = 0
    for method in methods:
        runs = report['methods'].get(method, {}).get('runs', [])
        for run in runs:
            final_changes += run['initial'] != run['selected']
            for label, audit in run['audits'].items():
                t = audit['transition']
                reg = t['binary_regression']
                cov = audit['coverage'].get('pass_at_k')
                rates = [' → '.join(value(cov[role][k]) for role in ('initial', 'selected')) if cov else '—'
                         for k in ('1', '2')]
                budget = run['matched_budget'].get('benchmarks', {}).get(label, {})
                gain = audit['ceg'].get('delta')
                by_benchmark[label][('positive' if gain > 0 else 'negative' if gain < 0 else 'tie') if gain is not None else 'missing'] += 1
                cells = [f"{method} (`{run['job']}`)", names[label],
                         *(scores(audit, role) for role in ('initial', 'selected', 'frozen')),
                         value(t['gain'].get('delta')), value(gain), value(t['no_update_noise'].get('range')),
                         f"{value(reg.get('value'))} ({value(reg.get('numerator'))}/{value(reg.get('denominator'))})", *rates,
                         ', '.join(value(m.get('delta')) for m in audit['checkpoint_ceg'].values()) or '—',
                         value(budget.get('evolved_minus_fixed_retry'))]
                lines.append('| ' + ' | '.join(cells) + ' |')
    lines += ['', '## 完整重跑与作业成本', '',
              '| 方法 | 成功运行 | HotpotQA 样本标准差 | MuSiQue 样本标准差 | AIME 样本标准差 | 实际请求数 | 预算匹配 |',
              '|---|---:|---:|---:|---:|---|---|']
    for method in methods:
        record = report['methods'].get(method, {})
        runs = record.get('runs', [])
        sd = [value(record.get('repeatability', {}).get(label, {}).get('sample_sd')) for label in names]
        lines.append('| ' + ' | '.join([method, str(len(runs)), *sd,
                      ', '.join(str(r['provider_requests']) for r in runs) or '—',
                      f"{sum(r['matched_budget']['status'] == 'ok' for r in runs)}/{len(runs)}"]) + ' |')
    lines += ['', '## 分析', '',
              f'已核验成功的方法 {len(report["methods"])}/{len(methods)}，其中累计 {final_changes} 次选中不同快照。']
    for key, counts in by_benchmark.items():
        lines.append(f'- {names[key]} 的 CEG 比较中，正 {counts["positive"]} 次、零 {counts["tie"]} 次、负 {counts["negative"]} 次。')
    lines += ['', '完整 JSON 保留每题分数、多次独立尝试、覆盖变化、证据状态、各角色开销和同预算回执。', '',
              '开发留出用于验收三套原生判分和审计链路。分数变化的最小单位由留出题数决定。', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    from flashrsi.runner import _ALGORITHMS
    import json
    manifest = json.loads((root/'data/receipt.json').read_text())
    if manifest.get('schema') != 'ftrsi.t1.expanded-dev.v1' or manifest.get('formal') is not False:
        raise ValueError('Expected the frozen expanded development manifest')
    report = build(root)
    write_json(root/'expanded-scores.json', report)
    (root/'expanded-scores.md').write_text(render(report, manifest, sorted(_ALGORITHMS)), encoding='utf-8')


if __name__ == '__main__':
    main()
