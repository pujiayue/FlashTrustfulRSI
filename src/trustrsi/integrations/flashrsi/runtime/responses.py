"""Budgeted official Responses transport; preserve native Codex item semantics."""
import json
from trustrsi.deepseek_debug import BASE_URL, MODEL, DeepSeekProvider
from trustrsi.cny_budget import cash_usage
from trustrsi.provider import write_json


class DeepSeekResponsesProvider(DeepSeekProvider):
    endpoint = BASE_URL + '/v1/responses'

    def invoke(self, protocol, body, request_id=None):
        if protocol != 'responses' or body.get('model') != MODEL or body.get('stream',False):
            raise ValueError('Expected nonstreaming official Responses')
        if not isinstance(request_id,str) or not request_id or len(request_id)>240:
            raise ValueError('Stable request identity required')
        if not isinstance(body.get('input'),list) or not body['input']:
            raise ValueError('Native Responses input items required')
        if body.get('store') is not False:
            raise ValueError('Provider persistence is not enabled')
        self._validate_tools(body, {'output': []})
        write_json(self.db.parent/(request_id+'-native.json'),body)
        payload=dict(body)
        # Installation telemetry is not model input and is not sent to providers.
        payload.pop('client_metadata',None)
        payload['max_output_tokens']=self.budget.per_call_output
        return self._invoke_body(payload,request_id)

    def _request_payload(self, body):
        return {**body,'stream':False},body['max_output_tokens']

    def _usage(self,response):
        usage=cash_usage(response) or {}
        return usage.get('prompt_tokens'),usage.get('completion_tokens')

    def _validate(self,response):
        validate_response(response)

    def _validate_tools(self,body,response):
        def names(tools):
            result=set()
            for tool in tools:
                if tool['type']=='namespace':result |= names(tool['tools'])
                elif tool['type'] in ('function','custom'):result.add(tool['name'])
                else:raise ValueError('Undeclared provider-hosted tool unsupported')
            return result
        allowed=names(body.get('tools',[]))
        for item in response['output']:
            if item['type'] in ('function_call','custom_tool_call') and item.get('name') not in allowed:
                raise ValueError('Returned tool was not declared by native Codex')


def validate_response(response):
    if (response.get('object')!='response' or response.get('model')!=MODEL
            or response.get('status')!='completed' or response.get('error')
            or not isinstance(response.get('id'),str) or not response.get('output')):
        raise ValueError('Incomplete or unexpected official Responses receipt')


def stream_response(response):
    """Deliver the archived complete response through native SSE framing."""
    events=[{'type':'response.created','response':{**response,'output':[]}}]
    events.extend({'type':'response.output_item.done','output_index':i,'item':item}
                  for i,item in enumerate(response['output']))
    events.append({'type':'response.completed','response':response})
    return ''.join(f'event: {event["type"]}\ndata: {json.dumps(event,ensure_ascii=False)}\n\n'
                   for event in events).encode()
