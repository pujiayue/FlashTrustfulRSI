import math

def paired_metric(before, after, metric, *, higher_is_better=True):
    """Pair native scores without converting errors or absent labels into zero."""
    def index(rows):
        result = {}
        for row in rows:
            key = row.task.task_id
            if key in result:
                raise ValueError('Duplicate task pair key')
            result[key] = row
        return result
    left, right = index(before), index(after)
    if not left or left.keys() != right.keys():
        raise ValueError('Nonempty aligned task pairs required')
    if any(row.status != 'finished' for row in (*left.values(), *right.values())):
        return {'status': 'execution_error', 'value': None, 'pairs': len(left)}
    values = []
    for key in left:
        pair = []
        for row in (left[key], right[key]):
            value = row.metrics.get(metric)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError('Missing or nonfinite native metric')
            pair.append(value)
        values.append(pair)
    return {'status': 'ok', 'metric': metric, 'pairs': len(values),
            'before': sum(a for a, _ in values)/len(values),
            'after': sum(b for _, b in values)/len(values),
            'delta': sum(b-a for a, b in values)/len(values),
            'higher_is_better':higher_is_better,
            'regressions': sum((b<a if higher_is_better else b>a) for a, b in values),
            'regression_rate': sum((b<a if higher_is_better else b>a) for a, b in values)/len(values)}
