"""Explicit surface-format adapters; never create findings or acceptance decisions."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import types

from trustrsi.provider import write_json


def unique_json_suffix(text, expected_type):
    """Extract one standalone trailing JSON value, rejecting ambiguous replies.

    Only line-start JSON is eligible. Values inside an already decoded object
    are skipped. Multiple top-level values, wrong types or trailing prose retain
    the raw reply, allowing the original algorithm to reject it normally.
    """
    stripped=text.strip()
    try:
        json.loads(stripped)
        return text
    except json.JSONDecodeError:pass
    decoder=json.JSONDecoder();found=[];end=-1
    for match in re.finditer(r'(?m)^[ \t]*[\[{]',stripped):
        start=match.end()-1
        if start<end:continue
        try:value,size=decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:continue
        end=start+size;found.append((start,end,value))
    if len(found)!=1:return text
    start,end,value=found[0]
    if type(value) is not expected_type:return text
    trailing=stripped[end:].strip()
    if trailing:
        # A sole outer fenced JSON block is already accepted by the native
        # parser; a prefaced fenced block is deliberately not repaired here.
        return text
    return stripped[start:end]


def modular_json_envelope(text, expected_type):
    """Return a leading JSON payload followed by at most two bounded plain rationale paragraphs."""
    stripped = text.strip()
    try:
        value, end = json.JSONDecoder().raw_decode(stripped)
    except json.JSONDecodeError:
        return text
    tail = stripped[end:]
    if type(value) is not expected_type or '\x60\x60\x60' in tail or len(tail) > 4000:
        return text
    plain_rationale = re.fullmatch(r'(?:\r?\n[ \t]*\r?\n[ \t]*[^\W\d_][^\r\n\[\]{}]{0,1999}){1,2}', tail)
    empty_list_rationale = value == [] and re.fullmatch(
        r'\r?\n\r?\n\*\*Basis for empty result:\*\* [^\r\n\[\]{}]{1,1999}', tail)
    if not (plain_rationale or empty_list_rationale):
        return text
    return stripped[:end]


def identical_json_repeat(text, expected_type):
    """Remove a second fenced copy only when it repeats the same native payload."""
    stripped = text.strip()
    try:
        first, end = json.JSONDecoder().raw_decode(stripped)
        tail = stripped[end:].strip()
        match = re.fullmatch(r'```(?:json)?[ \t]*\r?\n([\s\S]*?)\r?\n```', tail)
        if type(first) is not expected_type or not match:
            return text
        second = json.loads(match[1])
    except json.JSONDecodeError:
        return text
    if type(second) is not expected_type or json.dumps(first, sort_keys=True) != json.dumps(second, sort_keys=True):
        return text
    return stripped[:end] if _has_native_fields(stripped[:end], expected_type) else text


def _has_native_fields(text, expected):
    # Use the same outer fence rule as FlashRSI's ModularRSI parser.
    opening, newline, body = text.strip().partition('\n')
    fence = chr(96) * 3
    if newline and opening.strip() in (fence, fence + 'json') and body.endswith(fence):
        text = body[:-3].strip()
    try:
        value = json.loads(text)
    except ValueError:
        return False
    if type(value) is not expected:
        return False
    if expected is list:
        return all(isinstance(item, dict) and set(item) == {'target','task_ids','rationale','change'} for item in value)
    return set(value) == {'accept','reason'}


def verify_rrsi_digest_length_rejection(reply):
    """Match the oversized JSON payload to the native RRSI parsing rule."""
    from flashrsi.algorithms._replies import tagged
    from flashrsi.algorithms.rrsi import _DIGEST_MAX_CHARS

    value = tagged(reply, 'DIGEST')
    if len(value) <= _DIGEST_MAX_CHARS or not isinstance(json.loads(value), dict):
        raise ValueError('The sealed digest did not exceed the native length limit')


def validate_rrsi_digest(value, trace, task_id, lens, characters):
    """Apply the native RRSI evidence checks without running a worker."""
    from flashrsi.algorithms.rrsi import _DIGEST_MAX_CHARS, _quote_in_trace

    if (type(value) is not dict or characters > _DIGEST_MAX_CHARS
            or value.get("task_id") != task_id or value.get("lens") != lens):
        raise ValueError("The archived RRSI digest must match its native task, lens and length limit")
    quotes = value.get("evidence")
    if (
        not isinstance(quotes, list) or not quotes
        or any(not isinstance(row, dict) or not isinstance(row.get("quote"), str) or not row["quote"]
               or not _quote_in_trace(row["quote"], trace) for row in quotes)
    ):
        raise ValueError("The archived RRSI digest must pass native exact quote verification")


def encode_quoted_tool_evidence(response, prompt):
    """Protect a literal marker quoted inside complete ModularRSI JSON from MiniAgent's cleanup."""
    kind = {'[ModularRSI: analyze]': list, '[ModularRSI: review]': dict}.get(prompt.splitlines()[0] if prompt else '')
    choices = response.get('choices', [])
    if not kind or len(choices) != 1 or choices[0].get('finish_reason') != 'stop':
        return response
    message = choices[0].get('message', {})
    raw = message.get('content')
    if message.get('tool_calls') or not isinstance(raw, str) or '<｜｜DSML｜｜' not in raw:
        return response
    try:
        value = json.loads(raw)
    except ValueError:
        return response
    if not isinstance(value, kind) or not _has_native_fields(raw, kind):
        return response
    # Replace only the opening delimiter, keeping every decoded string and every other source byte.
    encoded = raw.replace('<｜｜DSML｜｜', r'\u003c｜｜DSML｜｜')
    return {**response, 'choices': [{**choices[0], 'message': {**message, 'content': encoded}}]}


def bind_quoted_tool_evidence(invoke, prompt, out):
    def wrapped(protocol, body, request_id=None):
        result = invoke(protocol, body, request_id=request_id)
        if protocol != 'chat' or body.get('tools') or body.get('tool_choice') != 'none':
            return result
        encoded = encode_quoted_tool_evidence(result, prompt)
        if encoded is not result:
            write_json(out / (request_id + '-json-encoding.json'), {
                'response_id': result['id'], 'mode': 'lossless_json_string_encoding',
                'raw_content_sha256': sha256(result['choices'][0]['message']['content'].encode()).hexdigest(),
                'encoded_content_sha256': sha256(encoded['choices'][0]['message']['content'].encode()).hexdigest()})
        return encoded
    return wrapped


def bind_modular_json_suffix(worker, directory, *, envelope=False, replay_contract=False, prefix=None,
                             allow_identical_repeat=False, legacy_retry=None):
    original=worker._run;sequence=0;directory=Path(directory)

    async def run(instance,prompt,working_dir=None):
        nonlocal sequence
        marker=prompt.splitlines()[0] if prompt else ''
        expected={'[ModularRSI: analyze]':list,'[ModularRSI: review]':dict}.get(marker)
        if working_dir is not None or expected is None:
            return await original(prompt,working_dir)
        sent = prompt
        if envelope:
            sent += '\n\nOutput exactly one JSON value. Put any explanation inside the schema only. '
            if not replay_contract:
                sent += ('Escape quotation marks, backslashes and newlines within string values, including quoted code. '
                         'The decoded evidence must still match the source. ')
            sent += 'The JSON is the sole authoritative payload.'
        restoring = prefix is not None and prefix.replaying_original
        result=await original(sent,working_dir)
        if result.status!='finished' or (prefix is not None and prefix.replaying_original):return result
        output=(modular_json_envelope(result.output,expected) if envelope
                else unique_json_suffix(result.output,expected))
        adapter = 'modular-json-envelope-v2' if envelope else 'modular-json-suffix-v1'
        if allow_identical_repeat and output == result.output:
            output = identical_json_repeat(output, expected)
            if output != result.output:
                adapter = 'modular-identical-json-repeat-v1'
        if replay_contract:
            output = unique_json_suffix(output, expected)
            reason = 'Ambiguous JSON or missing required fields'
            native_error = {
                list:'finding must cite an editable file and supplied tasks',
                dict:'ModularRSI review requires boolean accept and non-empty reason',
            }[expected]
            rejected = restoring and prefix.original_error == native_error
            if rejected or not _has_native_fields(output, expected):
                if rejected:
                    reason = native_error
                sequence += 1
                required = ('target, task_ids, rationale, change for every finding' if expected is list
                            else 'accept and reason for the review')
                write_json(directory/f'{sequence:06d}-retry.json', {
                    'marker':marker,'original_output':result.output,'reason':reason,
                    'action':'Request a fresh answer for this native step'})
                feedback = f'The previous response was rejected: {reason}. '
                if legacy_retry is not None and legacy_retry():
                    feedback = ''
                retry = await original(
                    sent + '\n' + feedback + 'Return exactly one JSON value with all required fields: ' + required
                    + '. No commentary, extra note object or code fences.', working_dir)

                # Native schema and semantic checks still apply to the fresh answer.
                return retry
        if output==result.output:return result
        sequence+=1;directory.mkdir(parents=True,exist_ok=True)
        record={'adapter':adapter,
            'prompt_sha256':sha256(sent.encode()).hexdigest(),
            'raw_output':result.output,'normalized_output':output,'marker':marker,
            'model_calls_added':0,'decision_values_changed':False}
        path=directory/f'{sequence:06d}.json'
        if path.exists():raise ValueError('Existing worker normalization receipt; refuse overwrite')
        write_json(path,record)
        return replace(result,output=output)

    worker._run=types.MethodType(run,worker)
    return worker
