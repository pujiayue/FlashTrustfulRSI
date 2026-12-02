"""Reproduce archived source-file operations without executing model-generated code."""
import json


def replay_operations(messages, tools):
    """Match every recorded tool reply to one original declared file operation."""
    pending = {}
    completed = set()
    count = 0
    for message in messages:
        if message.get('role') == 'assistant':
            if pending:
                raise ValueError('Library tool replies are missing before the next assistant turn')
            for call in message.get('tool_calls') or ():
                ident = call['id']
                if ident in completed or ident in pending or call.get('type')!='function':
                    raise ValueError('Repeated or unsupported library tool call')
                function = call['function']
                if function['name']!='library_files':
                    raise ValueError('Only the archived declared source-file tool may be replayed')
                arguments = json.loads(function['arguments'])
                if not isinstance(arguments,dict):
                    raise ValueError('Library tool arguments must be an object')
                pending[ident] = dict(name=function['name'],arguments=arguments)
        elif message.get('role') == 'tool':
            call = pending.pop(message['tool_call_id'],None)
            if call is None:
                raise ValueError('Unmatched library tool result')
            actual = tools.call(call)
            if actual != json.loads(message['content']):
                raise ValueError('Original library tool observation did not reproduce')
            completed.add(message['tool_call_id'])
            count += 1
    if pending or not count:
        raise ValueError('Incomplete archived library tool observations')
    return count


def normalized_message(message):
    """Transport-only optional fields do not change the recorded conversation."""
    result = {k:v for k,v in message.items() if v is not None and k!='reasoning_content'}
    if 'tool_calls' in result:
        result['tool_calls'] = [{k:v for k,v in c.items() if k!='index'} for c in result['tool_calls']]
    return result


def verify_conversation(native, calls, invocation):
    """Bind each native assistant turn and its preceding context to paid receipts."""
    messages = [normalized_message(m) for m in native['messages']]
    turns = [i for i,m in enumerate(messages) if m.get('role')=='assistant']
    if len(turns)!=len(calls) or native['stop_reason']!='completed' or not calls:
        raise ValueError('Library source did not finish with a complete official call history')
    for ordinal,(index,call) in enumerate(zip(turns,calls,strict=True),1):
        name,request,response,*_ = call
        choice, = response['choices']
        if (name != f'{invocation}-{ordinal:04d}'
                or [normalized_message(m) for m in request['messages']] != messages[:index]
                or normalized_message(choice['message']) != messages[index]):
            raise ValueError('Library conversation differs from its official provider receipt')
    if native['answer'] != messages[-1].get('content') or messages[-1]['role']!='assistant':
        raise ValueError('Library final answer differs from the settled response')
