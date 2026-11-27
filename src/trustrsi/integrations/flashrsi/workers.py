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
    if (type(value) is not expected_type
            or '\x60\x60\x60' in tail
            or len(tail) > 4000
            or not re.fullmatch(r'(?:\r?\n[ \t]*\r?\n[ \t]*[^\W\d_][^\r\n\[\]{}]{0,1999}){1,2}', tail)):
        return text
    return stripped[:end]


def bind_modular_json_suffix(worker, directory, *, envelope=False):
    original=worker._run;sequence=0;directory=Path(directory)

    async def run(instance,prompt,working_dir=None):
        nonlocal sequence
        marker=prompt.splitlines()[0] if prompt else ''
        expected={'[ModularRSI: analyze]':list,'[ModularRSI: review]':dict}.get(marker)
        if working_dir is not None or expected is None:
            return await original(prompt,working_dir)
        sent = prompt
        if envelope:
            sent += ('\n\nOutput exactly one JSON value. Put any explanation inside the schema only. '
                     'Escape quotation marks, backslashes and newlines within string values, including quoted code. '
                     'The decoded evidence must still match the source. The JSON is the sole authoritative payload.')
        result=await original(sent,working_dir)
        if result.status!='finished':return result
        output=(modular_json_envelope(result.output,expected) if envelope
                else unique_json_suffix(result.output,expected))
        if output==result.output:return result
        sequence+=1;directory.mkdir(parents=True,exist_ok=True)
        record={'adapter':'modular-json-envelope-v2' if envelope else 'modular-json-suffix-v1',
            'prompt_sha256':sha256(sent.encode()).hexdigest(),
            'raw_output':result.output,'normalized_output':output,'marker':marker,
            'model_calls_added':0,'decision_values_changed':False}
        path=directory/f'{sequence:06d}.json'
        if path.exists():raise ValueError('Existing worker normalization receipt; refuse overwrite')
        write_json(path,record)
        return replace(result,output=output)

    worker._run=types.MethodType(run,worker)
    return worker
