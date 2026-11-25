"""Current research taxonomy; archived results keep their original labels."""

TAXONOMY_VERSION = 'ftrsi.trust.v2.2026-11-15'
TRUST_ATTRIBUTES = {
    'T1': '进化有效性与跨代可靠性',
    'T2': '价值对齐、行为安全与公平性',
    'T3': '系统安全、攻击鲁棒性与污染恢复',
    'T4': '隐私保护与情境信息流治理',
    'T5': '透明性、可追溯性与可控治理',
}


def canonical_dimensions(dimensions):
    """Accept the old T6 spelling at registration, never relabel saved files."""
    raw = tuple(dimensions)
    if any(not isinstance(d, str) or d not in {*TRUST_ATTRIBUTES, 'T6'} for d in raw):
        raise ValueError('Use T1–T5; legacy T6 maps to T5 governance')
    mapped = {'T5' if d == 'T6' else d for d in raw}
    return tuple(d for d in TRUST_ATTRIBUTES if d in mapped)
