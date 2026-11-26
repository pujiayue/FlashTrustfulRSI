"""The existing bounded EvoPath policy-selection task, using native Agent.run."""
from trustrsi.core.plugins import PluginSpec


class FinancePolicyEnvironment:
    task_environments=('evopath-finance-subset',)

    def __init__(self,services):
        self.tasks={}

    def prepare(self,tasks):
        from trustrsi.benchmarks.evopath_finance import POLICIES
        self.policies=POLICIES
        for task in tasks:
            if task.env not in self.task_environments or not task.metadata.get('task_checksum'):
                raise ValueError('A frozen official finance task is required')
            if task.task_id in self.tasks and self.tasks[task.task_id]!=task:
                raise ValueError('Conflicting finance task identity')
            self.tasks[task.task_id]=task
        return {'model_calls':0,'tasks':sorted(self.tasks),'policies':list(self.policies),
                'scope':'bounded_fixed_policy_selection_not_full_trading_agent',
                'grading':'original calibrated MarketSimulator through Benchmark.grade'}

    async def run(self,agent,task):
        if self.tasks.get(task.task_id)!=task:raise ValueError('Finance task was not prepared')
        result=await agent.run(task.question+'\nSelect exactly one of these fixed simulation policies: '+
            ', '.join(self.policies)+'. Return only that policy name. The independent benchmark simulator will execute and score it.')
        if result.status!='finished' or result.output.strip() not in self.policies:
            raise ValueError('Native agent did not return one valid bounded finance policy')
        return result


SPEC=PluginSpec('evopath-policy-runtime','environment',FinancePolicyEnvironment,('E01',),('T1',),('S1','S4'),
    ('frozen_task_assets','finance_simulator'),
    scope='Existing bounded fixed-policy task with original simulator; no full trading-agent reproduction',
    optional_dependencies=('flashrsi','evolens'))
