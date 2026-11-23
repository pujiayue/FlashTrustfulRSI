"""Interpret declarations without inferring runtime support."""


def check_declarations(capabilities):
    if any(type(value) is not bool and value is not None for value in capabilities.values()):
        raise ValueError('Capabilities must be true, false or null')


def unmet_requirements(requirements, capabilities):
    missing = [name for name in requirements if capabilities.get(name) is None]
    denied = [name for name in requirements if capabilities.get(name) is False]
    return missing, denied
