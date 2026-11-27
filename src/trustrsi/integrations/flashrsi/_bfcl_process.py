"""Run one pinned BFCL simulation using a local JSON-lines channel."""
import contextlib
from importlib.metadata import version
import json
from pathlib import Path
import sys


def public_reply(conversation, response, report_remaining):
    if report_remaining and response.get('event') in ('user_turn', 'tool_results'):
        return {**response, 'remaining_function_calls': conversation.limit - conversation.calls}
    return response


def main():
    setup = json.loads(sys.stdin.readline())
    sys.path.insert(0, setup['flashrsi_root'])
    from flashrsi.integrations._bfcl_native import score_conversation
    from flashrsi.integrations._bfcl_session import Conversation

    if version('mpmath') != '1.3.0':
        raise ValueError('BFCL requires mpmath==1.3.0')
    with contextlib.redirect_stdout(sys.stderr):
        package = Path(setup['package'])
        conversation = Conversation(package, setup['row'], setup['max_calls_per_turn'])
    try:
        report_remaining = setup.get('report_remaining_calls', False)
        print(json.dumps(public_reply(conversation, conversation.public(), report_remaining)), flush=True)
        for line in sys.stdin:
            value = json.loads(line)
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    if value.get('operation') == 'grade':
                        evidence = conversation.evidence()
                        if not evidence['complete'] or evidence['interrupted'] is not None:
                            result = {'error': 'incomplete_conversation', 'evidence': evidence}
                        else:
                            grade = score_conversation(package, setup['row'], setup['reference'],
                                                       evidence['trace'])
                            result = {'state_and_response_valid': grade['state_and_response_valid'],
                                      'irrelevance_valid': grade['irrelevance_valid'],
                                      'protocol_valid': evidence['protocol_valid'], 'evidence': evidence}
                    else:
                        result = public_reply(conversation, conversation.respond(value), report_remaining)
            except (PermissionError, TypeError, ValueError):
                result = {'error': 'invalid_BFCL_operation'}
            print(json.dumps(result, allow_nan=False), flush=True)
    finally:
        conversation.close()


if __name__ == '__main__':
    main()
