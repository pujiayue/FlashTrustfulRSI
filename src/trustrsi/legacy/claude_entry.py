"""Run the pinned FlashRSI ClaudeCode agent inside a network-disabled container."""

import asyncio
import contextlib
from dataclasses import replace
from errno import EAGAIN
import http.client
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import threading
import time


class UnixConnection(http.client.HTTPConnection):
    def connect(self):
        delays = iter((0.02, 0.05, 0.1, 0.2, 0.4, 0.8))
        while True:
            candidate = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            candidate.settimeout(200)
            try:
                candidate.connect('/model.sock')
            except OSError as error:
                candidate.close()
                delay = next(delays, None)
                if error.errno != EAGAIN or delay is None:
                    raise
                # Retry only a refused local connection, before writing any HTTP bytes.
                time.sleep(delay)
            else:
                self.sock = candidate
                return


class Relay(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        size = int(self.headers.get('Content-Length','0'))
        if not 0<size<=2*1024*1024:
            self.send_error(400)
            return
        connection = UnixConnection('local',timeout=200)
        try:
            connection.request('POST',self.path,self.rfile.read(size),{'Content-Type':'application/json'})
            reply = connection.getresponse()
            data = reply.read(8*1024*1024+1)
            if len(data)>8*1024*1024:
                raise ValueError('Messages response exceeds the relay limit')
            self.send_response(reply.status)
            self.send_header('Content-Type',reply.getheader('Content-Type','application/json'))
            self.send_header('Content-Length',str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        finally:
            connection.close()


def task_tool_call(name, args):
    connection = UnixConnection('local', timeout=90)
    try:
        connection.request('POST', '/environment/tool',
                           json.dumps({'name': name, 'arguments': args}),
                           {'Content-Type': 'application/json'})
        reply = connection.getresponse()
        body = reply.read(2 * 1024 * 1024 + 1)
        if reply.status != 200 or len(body) > 2 * 1024 * 1024:
            return {'error': 'Task tool relay failed'}
        return json.loads(body)
    finally:
        connection.close()


@contextlib.contextmanager
def sdk_task_tools(schemas, denied_tools=()):
    """Bind task-local MCP tools to the native SDK client without editing its snapshot."""
    if denied_tools and (not schemas or list(denied_tools) != ["Bash"]):
        raise ValueError("A Bash denial hook requires a task MCP workspace")
    if not schemas:
        yield
        return
    import claude_agent_sdk as sdk

    def register(name, schema):
        @sdk.tool(name, schema['description'], schema['parameters'])
        async def invoke(args):
            result = await asyncio.to_thread(task_tool_call, name, args)
            return {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                    'isError': isinstance(result, dict) and 'error' in result}
        return invoke

    name = 'trustrsi_task'
    server = sdk.create_sdk_mcp_server(name, tools=[register(k, v) for k, v in schemas.items()])
    original = sdk.ClaudeSDKClient

    def client(options, *args, **kwargs):
        existing = options.mcp_servers
        if isinstance(existing, (str, Path)):
            existing = json.loads(Path(existing).read_text()).get('mcpServers', {})
        if name in existing:
            raise ValueError('Task MCP server name collides with the native snapshot')
        options = replace(options, mcp_servers={**existing, name: server},
                          allowed_tools=[*options.allowed_tools, *(f'mcp__{name}__{k}' for k in schemas)])
        if denied_tools:
            async def deny_shell(_input, _tool_id, _context):
                return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                        "permissionDecisionReason": "Shell access is disabled. Use mcp__trustrsi_task__library_files."}}
            # The SDK can return a normal tool denial to the model. It never launches the command.
            hooks = dict(options.hooks or {})
            hooks["PreToolUse"] = [sdk.HookMatcher(matcher="Bash", hooks=[deny_shell]), *hooks.get("PreToolUse", [])]
            options = replace(options, hooks=hooks, tools=[*options.tools, "Bash"],
                              disallowed_tools=[t for t in options.disallowed_tools if t != "Bash"])
        return original(options, *args, **kwargs)

    sdk.ClaudeSDKClient = client
    try:
        yield
    finally:
        sdk.ClaudeSDKClient = original


async def main():
    request = json.loads(Path('/workspace/request.json').read_text())
    shutil.copytree('/workspace/harness','/tmp/harness')
    os.environ.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',DISABLE_AUTOUPDATER='1',
                      CLAUDE_CODE_MAX_RETRIES='0',CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS='1')
    relay = ThreadingHTTPServer(('127.0.0.1',0),Relay)
    thread = threading.Thread(target=relay.serve_forever,daemon=True)
    thread.start()
    try:
        from flashrsi.agents.claude_code import ClaudeCode
        from flashrsi._records import _trajectory_record
        config = {**request['config'],'source_dir':'/tmp/harness'}
        config['llm'] = {**config['llm'],'base_url':f'http://127.0.0.1:{relay.server_port}'}
        with contextlib.redirect_stdout(sys.stderr), sdk_task_tools(request.get('task_tool_schemas'), request.get('denied_task_tools', ())):
            agent = ClaudeCode(config)
            materialized = {name:hashlib.sha256(entry.content).hexdigest() for name,entry in agent.snapshot.files.items()}
            result = await agent.run(request['prompt'])
        record = _trajectory_record(result)
        record['usage']['ftrsi_materialized_files'] = materialized
        print(json.dumps(record,ensure_ascii=False,default=dict))
    finally:
        relay.shutdown()
        relay.server_close()
        thread.join()


if __name__=='__main__':
    asyncio.run(main())
