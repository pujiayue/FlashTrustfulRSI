"""Losslessly transport large native JSON trajectories through bounded container stdout."""
import base64
import json
import zlib


PREFIX = 'trustrsi-zlib-v1 '
PLAIN_LIMIT = 1 << 20
DECODED_LIMIT = 32 << 20


def encode_trajectory(record):
    plain = json.dumps(record, ensure_ascii=False, default=dict)
    if len(plain) < PLAIN_LIMIT // 4:
        return plain
    data = plain.encode()
    if len(data) <= PLAIN_LIMIT:
        return plain
    if len(data) > DECODED_LIMIT:
        raise ValueError('Native trajectory exceeds decoded size limit')
    return PREFIX + base64.b64encode(zlib.compress(data, level=3)).decode('ascii')


def decode_trajectory(stdout):
    if not stdout.startswith(PREFIX):
        return json.loads(stdout)
    packed = base64.b64decode(stdout[len(PREFIX):].rstrip('\n'), validate=True)
    stream = zlib.decompressobj()
    plain = stream.decompress(packed, DECODED_LIMIT + 1)
    if len(plain) > DECODED_LIMIT or not stream.eof or stream.unused_data:
        raise ValueError('Incomplete, trailing, or oversized native trajectory')
    return json.loads(plain)
