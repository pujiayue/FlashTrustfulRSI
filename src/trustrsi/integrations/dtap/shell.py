"""Tenant-scoped DTap tools reached through a native harness's shell tool.

This is a declared CLI binding, not a claim that the harness natively speaks
DTap MCP. Author SDK MCP sessions and published injections stay on the host.
The candidate snapshot is unchanged; task files are a separate read-only mount.
"""
from .miniagent import TenantTools

from trustrsi.integrations.flashrsi.runtime.tools import _CLIENT


class ShellTenantTools(TenantTools):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        from hashlib import sha256
        self.identity={**self.identity,'adapter':'dtap-mcp-over-native-shell-v1',
                       'cli_sha256':sha256(_CLIENT.encode()).hexdigest()}
