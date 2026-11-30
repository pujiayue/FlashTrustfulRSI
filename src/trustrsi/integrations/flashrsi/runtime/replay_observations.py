"""Normalize process-local details in sealed tool observations."""

import re


def normalize_offline_install_error(output):
    """Preserve the DNS error and package path while removing process addresses."""
    if "Temporary failure in name resolution" not in output:
        return output
    return re.sub(r"(<pip\._vendor\.urllib3\.connection\.HTTPSConnection object at )0x[0-9a-f]+(?=>)",
                  r"\1<address>", output)
