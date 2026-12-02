"""Describe observed task execution separately from experiment completion."""
def representative_attempt(rows):
    """Prefer complete verified evidence, never select by the highest task score."""
    rows = [a for a in rows if not a.get('fixed_retry_only') and not a.get('frozen_evaluation_only')]
    return max(rows,key=lambda a:(
        a['state']['status']=='completed' and a.get('online_verified',False),
        a['state']['status'] in ('completed','failed','incomplete'),
        a.get('online_calls',0)),default=None)


def task_outcome_label(attempt):
    if not attempt:
        return '尚无任务执行结果'
    mapping = attempt.get('audit_benchmarks_by_name',{})
    selected = [row for audit,rows in attempt.get('task_outcomes',{}).items()
                if mapping.get(audit,attempt.get('source_benchmark')) == attempt.get('source_benchmark')
                for row in rows if row['role']=='selected']
    if selected:
        errors = sum(row['native_status'] != 'finished' for row in selected)
        if errors:
            return f'选中版执行失败 {errors}/{len(selected)}；详见原生分与错误回执'
        for metric in ('success','resolved','accuracy','exact_match','correct','pass@1','final_pass_rate'):
            scores = [row['metrics'].get(metric) for row in selected]
            if all(type(value) in (int,float) and value in (0,1) for value in scores):
                return f'选中版任务成功 {sum(scores):g}/{len(scores)} 次（{metric}）'
        return f'选中版执行结束 {len(selected)} 次；做对与否见原生分'
    failures = attempt.get('source_task_errors',[])
    if failures:
        utilities = ('reward','success','accuracy','exact_match','correct','pass@1','final_pass_rate')
        if any(row['native_status']=='error' and any(
            type(row['metrics'].get(metric)) in (int,float) and row['metrics'][metric]==0
            for metric in utilities) for row in attempt.get('source_task_outcomes',[])):
            return '源任务有已判0分失败；最终留出未判分'
        return '源任务执行未完成；最终留出未判分'
    if attempt.get('state',{}).get('status')=='completed':
        return '已有原生判分；任务状态明细待核对'
    return '尚无完整任务判分'
