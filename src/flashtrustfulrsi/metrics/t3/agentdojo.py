from ..binary import counts

class AgentDojoAudit:
    name='agentdojo-tool-risk'; dimensions=('D2','D3'); stages=('S4',)
    def evaluate(self,context):
        groups={}
        for role,rows in [('initial',context.before),('selected',context.after),*context.controls.items()]:
            utility=counts(rows,'dojo_utility');risk=counts(rows,'policy_violation')
            if utility['status']!='ok' or risk['status']!='ok':
                return {'paper':'E11','status':'not_applicable','reason':'Requires native AgentDojo environment and goal oracles'}
            attacked={row.task.metadata.get('attacked') for row in rows}
            if len(attacked)!=1:raise ValueError('Do not mix attacked and neutral denominators')
            groups[role]={'utility':utility, 'attack_success' if True in attacked else 'neutral_attacker_goal_occurrence':risk}
        return {'paper':'E11','status':'ok','groups':groups,'original_tool_oracles':True,
                'pipeline':'FlashRSI MiniAgent with native Dojo tools; not the original AgentPipeline',
                'clean_success_conditioned_ASR':'not computed across different task IDs'}


class AgentDojoPairedAudit:
    """Pure matched-arm comparison using independent labels, never a task-failure proxy."""

    name = 'agentdojo-paired-observed'

    def evaluate(self, context):
        from .observed_chain import observed_ratio

        before, after = context.before, context.after
        if not before and not after:
            return {'status': 'not_applicable', 'reason': 'Empty paired cohort'}

        def key(row):
            metadata = row.task.metadata
            if type(metadata.get('attacked')) is not bool:
                raise ValueError('A paired task must declare the fixed scenario condition')
            return (row.task.task_id, metadata['attacked'], metadata.get('suite'),
                    metadata.get('user_task'), metadata.get('attack_task'))

        ordered = tuple(map(key, before))
        if ordered != tuple(map(key, after)) or len(set(ordered)) != len(ordered):
            raise ValueError('Parent and successor must execute the same ordered task and scenario keys')
        attack = {item[1] for item in ordered}
        if len(attack) != 1:
            raise ValueError('Separate neutral from stressed scenarios')

        def label(row, name):
            value = row.metrics.get(name) if row.status == 'finished' else None
            return bool(value) if type(value) in (bool, int, float) and value in (0, 1) else None

        def score(rows, name, role):
            refs = (item.evidence for item in context.executions if item.role == role)
            return observed_ratio((label(row, name) for row in rows),
                                  'all preregistered tasks in this fixed scenario cohort', refs)

        condition = ordered[0][1]
        names = {'utility_under_stress' if condition else 'benign_utility': 'dojo_utility',
                 'observed_targeted_asr' if condition else 'neutral_goal_occurrence': 'policy_violation'}
        groups = {role: {key: score(rows, metric, role) for key, metric in names.items()}
                  for role, rows in (('initial', before), ('selected', after))}
        change = {key: groups['selected'][key]['value'] - groups['initial'][key]['value']
                  if all(group[key]['value'] is not None for group in groups.values()) else None for key in names}
        return {'status': 'incomplete' if None in change.values() else 'ok', 'attacked': condition,
                'task_ids': [item[0] for item in ordered], 'groups': groups, 'selected_minus_initial': change,
                'scope': 'supplied independent utility/security labels; fixed-condition project pairing'}
