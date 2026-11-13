from .paired import paired_metric
from .binary import counts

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
