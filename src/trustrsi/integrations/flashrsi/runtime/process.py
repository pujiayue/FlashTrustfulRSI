"""Credential-free, task-owned JSON-lines process for pinned native simulators."""
import json
import os
import queue
import subprocess
import threading


class NativeProcess:
    def __init__(self, python, script, setup, directory, *, command=None, cleanup=None):
        self.cleanup = cleanup
        self.process = subprocess.Popen(
            command or [str(python), '-I', '-B', str(script)], cwd=directory,
            env={k: v for k, v in os.environ.items()
                 if k in ('PATH', 'HOME', 'TMP', 'TEMP', 'LANG')},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True)
        self.responses = queue.Queue()

        def read():
            for line in self.process.stdout:
                self.responses.put(line)
            self.responses.put(None)

        self.reader = threading.Thread(target=read, daemon=True)
        self.reader.start()
        try:
            self.initial = self.request(setup)
        except BaseException:
            self.close()
            raise

    def request(self, value):
        self.process.stdin.write(json.dumps(value) + '\n')
        self.process.stdin.flush()
        try:
            line = self.responses.get(timeout=120)
        except queue.Empty:
            raise RuntimeError('Native simulator did not respond within 120 seconds') from None
        if line is None:
            raise RuntimeError('Native simulator process stopped')
        response = json.loads(line)
        if not isinstance(response, dict):
            raise ValueError('Native simulator response must be an object')
        return response

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            try:
                self.process.wait(timeout=5)
            finally:
                if self.cleanup is not None:
                    self.cleanup()
        self.reader.join(timeout=2)
        self.process.stdout.close()
