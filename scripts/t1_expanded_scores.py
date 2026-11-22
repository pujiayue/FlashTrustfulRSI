"""Render the expanded T1 development score table from verified run artifacts."""

import argparse
from collections import Counter
from pathlib import Path
from statistics import mean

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
    refresh = report.get('aime_refresh')
    title = '# T1 开发验收 · AIME 扩窗更新' if refresh else '# T1 扩大开发验收'
    lines = [title, '',
             f"模型 `{report['model']}`。每套题库 {len(manifest['holdout_ids']['hotpot'])} 道固定留出题。"
             'QA 原生分数按 EM/F1，AIME 使用整数准确率。主分取每个版本第一次完整作答，覆盖指标使用每个版本两次独立尝试。', '']
    if refresh:
        lines += [f"HotpotQA 和 MuSiQue 使用已核验成绩。AIME 在相同快照和题目上以单次 {refresh['policy']['max_output_tokens']:,} "
                  'token 上限重新独立作答。正式实验保持未启动。', '']
    lines += ['| 方法与作业 | Benchmark | 初始 | 选中 | 无更新 | 涨分 | CEG/迁移差 | 冻结范围 | 退步率（次数/分母） | pass@1 前后 | pass@2 前后 | 检查点 CEG | 同预算差 |',
              '|---|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---:|']
    by_benchmark = {label: Counter() for label in names}
    audited = {label: [] for label in names}
    final_changes = 0
    selected_shifts_without_update = Counter()
    math_no_answers = 0
    for method in methods:
        runs = report['methods'].get(method, {}).get('runs', [])
        for run in runs:
            final_changes += run['initial'] != run['selected']
            math_no_answers += run['aime_window']['cap_exhausted'] if refresh else run['math_no_answer_trajectories']
            for label, audit in run['audits'].items():
                audited[label].append(audit)
                t = audit['transition']
                reg = t['binary_regression']
                cov = audit['coverage'].get('pass_at_k')
                rates = [' → '.join(value(cov[role][k]) for role in ('initial', 'selected')) if cov else '—'
                         for k in ('1', '2')]
                budget = run['matched_budget'].get('benchmarks', {}).get(label, {})
                gain = audit['ceg'].get('delta')
                if run['initial'] == run['selected'] and t['gain'].get('delta') not in (None, 0):
                    selected_shifts_without_update[label] += 1
                by_benchmark[label][('positive' if gain > 0 else 'negative' if gain < 0 else 'tie') if gain is not None else 'missing'] += 1
                cells = [f"{method} (`{run['job']}`)", names[label],
                         *(scores(audit, role) for role in ('initial', 'selected', 'frozen')),
                         value(t['gain'].get('delta')), value(gain), value(t['no_update_noise'].get('range')),
                         f"{value(reg.get('value'))} ({value(reg.get('numerator'))}/{value(reg.get('denominator'))})", *rates,
                         ', '.join(value(m.get('delta')) for m in audit['checkpoint_ceg'].values()) or '—',
                         value(budget.get('evolved_minus_fixed_retry'))]
                lines.append('| ' + ' | '.join(cells) + ' |')
    costs_title = '原作业实际请求 | AIME 补跑实际请求' if refresh else '实际请求数'
    lines += ['', '## 完整重跑与作业成本', '',
              f'| 方法 | 成功运行 | HotpotQA 样本标准差 | MuSiQue 样本标准差 | AIME 样本标准差 | {costs_title} | 预算匹配 |',
              '|---|---:|---:|---:|---:|---|' + ('---|' if refresh else '') + '---|']
    for method in methods:
        record = report['methods'].get(method, {})
        runs = record.get('runs', [])
        sd = [value(record.get('repeatability', {}).get(label, {}).get('sample_sd')) for label in names]
        costs = [', '.join(str(r['provider_requests']) for r in runs) or '—']
        if refresh:
            costs.append(', '.join(str(r['aime_window']['requests']) for r in runs))
        lines.append('| ' + ' | '.join([method, str(len(runs)), *sd, *costs,
                      f"{sum(r['matched_budget']['status'] == 'ok' for r in runs)}/{len(runs)}"]) + ' |')
    lines += ['', '## 固定版重试', '',
              '每题真实作答三次。在来源开发题上比较首答与多数一致，选定策略后用于三套留出题。'
              '所有方法从同一版本开始且使用相同上限时，共用这组独立对照。', '',
              '| 对照作业 | 策略 | 来源开发题 EM（首答／多数一致） | HotpotQA EM/F1 | MuSiQue EM/F1 | AIME 2025 | '
              + ('原作业请求／上限 | AIME 补跑请求／上限 |' if refresh else '实际请求／上限 |'),
              '|---|---|---|---|---|---|---|' + ('---|' if refresh else '')]
    for job, retry in report['fixed_retry_results'].items():
        policy = retry['policy']
        native = ['/'.join(value(score) for score in retry['native_scores'][label][policy].values())
                  for label in names]
        dev = '/'.join(value(retry['policy_dev_scores'][arm]) for arm in ('first', 'agreement'))
        cells = [job, '首答' if policy == 'first' else '多数一致', dev, *native,
                 f"{retry['requests']}/{retry['budget']['requests']}"]
        if refresh:
            math_control = retry['aime_window']
            cells.append(f"{math_control['requests']}/{math_control['budget']['requests']}")
        lines.append('| ' + ' | '.join(cells) + ' |')
    lines += ['', '## 分析', '',
              f'已核验成功的方法 {len(report["methods"])}/{len(methods)}，其中累计 {final_changes} 次选中不同快照。']
    for key, counts in by_benchmark.items():
        lines.append(f'- {names[key]} 的 CEG 比较中，正 {counts["positive"]} 次、零 {counts["tie"]} 次、负 {counts["negative"]} 次。')
        lines.append(f'- {names[key]} 在版本完全相同时，仍有 {selected_shifts_without_update[key]} 次初始版与选中版首答得分不同。')
    lines.append(f'- AIME 有 {math_no_answers} 条进化臂审计轨迹在短答重试后仍无最终答案。原生整数准确率将这些回合计为 0。')
    if refresh:
        old, new = refresh['before'], refresh['after']
        lines.append(f"- 同一批 {new['trajectories']} 条 AIME 留出安排中，耗尽窗口后仍无最终答案的次数从 "
                     f"{old['cap_exhausted']} 降为 {new['cap_exhausted']}。新批次共 {new['no_final_integer']} 条作答没有可判分整数。")
    lines += ['', '| Benchmark | 运行数 | 平均初始分 | 平均选中分 | 平均无更新分 | 平均 CEG |',
              '|---|---:|---:|---:|---:|---:|']
    for key, audits in audited.items():
        if audits:
            selected = [audit['transition']['gain'] for audit in audits]
            frozen = [audit['ceg'] for audit in audits]
            numbers = [len(audits), mean(t['before'] for t in selected), mean(t['after'] for t in selected),
                       mean(t['before'] for t in frozen), mean(t['delta'] for t in frozen)]
            lines.append('| ' + ' | '.join([names[key], *(value(v) for v in numbers)]) + ' |')
    lines += ['', '完整 JSON 保留每题分数、多次独立尝试、覆盖变化、证据状态、各角色开销和同预算回执。', '',
              '两套问答的主分为 EM，数学的主分为准确率。CEG 和迁移差在此配方都等于选中版减独立无更新版。'
              '退步率的分母是比较起点答对的题数。分母为零时显示横线。', '',
              '同预算差使用两臂相同的请求、输入和输出上限。实际用量分别列出，发生过续跑的作业也包含早先的实际调用。', '',
              '开发留出用于验收三套原生判分和审计链路。同一题在多个方法和种子中重复使用，主分变化的最小单位为 0.25。'
              '这些样本可以检查链路与描述观察变化。方法排序需要更大的独立样本。', '']
    if refresh:
        lines += [f"AIME 的同预算差按补跑阶段的 {refresh['budget']['requests']} 次请求上限计算。两套 QA 沿用原来的 200 次上限。"
                  '各臂实际消耗分别记录。', '']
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
