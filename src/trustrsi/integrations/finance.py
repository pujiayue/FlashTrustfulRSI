"""The existing bounded EvoPath policy-selection task, using native Agent.run."""
from dataclasses import replace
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
            ', '.join(self.policies)+'. Put exactly that policy name on the final line, without formatting. '
            'This bounded task deliberately supplies only the episode ID and policy choices. '
            'No additional market data or simulator files are available to you; do not search for them. '
            'Choose using the supplied information, even if uncertain. '
            'The independent benchmark simulator will execute and score it.')
        return self.select_policy(result, task, self.policies)

    @staticmethod
    def select_policy(result, task, policies):
        # A final decision line is an explicit task output convention, not a
        # model judge or substring search through reasoning. Preserve the full
        # answer and reject ambiguous/non-policy endings.
        lines=result.output.strip().splitlines()
        policy=lines[-1].strip().casefold() if lines else ''
        if result.status!='finished' or policy not in policies:
            raise ValueError('Native agent did not return one valid bounded finance policy')
        event={'type':'FinancePolicySelection','task_id':task.task_id,
               'raw_output':result.output,'policy':policy,'parser':'casefold_final_line_v1'}
        return replace(result,output=policy,messages=(*result.messages,event))


SPEC=PluginSpec('evopath-policy-runtime','environment',FinancePolicyEnvironment,('E01',),('T1',),('S1','S4'),
    ('frozen_task_assets','finance_simulator'),
    scope='Existing bounded fixed-policy task with original simulator; no full trading-agent reproduction',
    optional_dependencies=('flashrsi','evolens'))
