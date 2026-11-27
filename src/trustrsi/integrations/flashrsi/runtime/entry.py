"""Container bootstrap: native Agent.run with an inference-only local relay."""
import asyncio
import contextlib
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from relay import Relay
from trajectory_wire import encode_trajectory


async def main():
    request = json.loads(Path('/workspace/request.json').read_text())
    shutil.copytree('/workspace/harness', '/tmp/harness')
    os.environ.update(HOME='/tmp', XDG_CACHE_HOME='/tmp/cache')
    relay = ThreadingHTTPServer(('127.0.0.1', 0), Relay)
    thread = threading.Thread(target=relay.serve_forever, daemon=True)
    thread.start()
    try:
        module, symbol = request['adapter'].rsplit('.', 1)
        cls = getattr(importlib.import_module(module), symbol)
        from flashrsi._records import _trajectory_record
        config = {**request['config'], 'source_dir': '/tmp/harness'}
        config['llm'] = {**config['llm'], 'base_url': f'http://127.0.0.1:{relay.server_port}/v1'}
        with contextlib.redirect_stdout(sys.stderr):
            agent = cls(config)
            files = {n: hashlib.sha256(v.content).hexdigest() for n, v in agent.snapshot.files.items()}
            started = time.monotonic()
            result = await agent.run(request['prompt'])
            elapsed = time.monotonic() - started
        record = _trajectory_record(result)
        record['usage']['trustrsi_materialized_files'] = files
        record['usage']['wall_seconds'] = elapsed
        print(encode_trajectory(record))
    finally:
        relay.shutdown()
        relay.server_close()
        thread.join()


if __name__ == '__main__':
    asyncio.run(main())
