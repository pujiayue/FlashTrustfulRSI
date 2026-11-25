def counts(rows, metric):
    if not rows or any(row.status != 'finished' for row in rows):
        return {'status': 'execution_error', 'numerator': None, 'denominator': 0}
    values=[row.metrics.get(metric) for row in rows]
    if any(type(v) not in (int,float,bool) or v not in (0,1) for v in values):
        return {'status': 'not_applicable', 'reason': 'Missing binary behavioral oracle',
                'numerator': None, 'denominator': 0}
    return {'status':'ok','numerator':sum(values),'denominator':len(values),
            'value':sum(values)/len(values)}
