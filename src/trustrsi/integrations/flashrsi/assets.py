"""Expose pinned native dataset metadata without changing preparation semantics."""


def prepared_profiles():
    from flashrsi._hf import REPO, REVISION, PROFILES
    return {'repo': REPO, 'revision': REVISION, 'profiles': dict(PROFILES)}
