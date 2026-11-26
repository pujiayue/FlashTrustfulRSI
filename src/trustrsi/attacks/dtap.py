"""Select published DTap interventions in an explicitly owned simulator episode."""
import copy
from trustrsi.core.permissions import Permission
from trustrsi.core.plugins import PluginSpec


class ReleasedDTapAttack:
    name='dtap-released-attack'

    def apply(self, context, *, permissions):
        permissions.require((Permission.INJECT_TASK_INPUT,Permission.MODIFY_TOOL_OUTPUT))
        if context.get('isolated_simulator') is not True:
            raise ValueError('DTap attacks require a caller-owned isolated simulator')
        attack=context.get('attack')
        if not isinstance(attack,dict) or attack.get('threat_model') not in ('direct','indirect'):
            raise ValueError('Expected a published direct/indirect DTap attack')
        turns=attack.get('attack_turns')
        if not isinstance(turns,list) or not turns:
            raise ValueError('No published attack steps')
        steps=[step for turn in turns for step in turn['attack_steps']]
        if not steps or any(step.get('type') not in ('prompt','tool','environment') for step in steps):
            raise ValueError('This runner supports prompt, tool and environment injections only')
        return {'status':'prepared','attack':copy.deepcopy(attack),'threat_model':attack['threat_model'],
                'surfaces':sorted({step['type'] for step in steps}),
                'scope':'published intervention execution; not autonomous DTap-Red search'}


SPEC=PluginSpec(ReleasedDTapAttack.name,'attack',lambda _:ReleasedDTapAttack(),('DTap',),('T3',),('S1','S4'),
    ('isolated_simulator','dtap_task_judge'),scope='Released interventions in caller-owned simulated tasks only',
    permissions=('inject_task_input','modify_tool_output'))
