"""Scoped offline runtime for the public plugin path."""

import asyncio
from dataclasses import dataclass
import inspect
from pathlib import Path
import tempfile
from typing import Protocol

from flashtrustfulrsi.core.results import JsonRecord, content_digest, require_identifier


@dataclass(frozen=True)
class InferenceRequest(JsonRecord):
    schema = 'ftrsi.inference-request.v1'
    request_id: str
    model: str
    prompt: str
    max_output_tokens: int

    def __post_init__(self):
        require_identifier(self.request_id)
        if self.model != 'deepseek-flash' or not isinstance(self.prompt, str) or not self.prompt:
            raise ValueError('Expected a nonempty request for deepseek-flash')
        if type(self.max_output_tokens) is not int or self.max_output_tokens < 1:
            raise ValueError('Expected a positive output cap')


@dataclass(frozen=True)
class InferenceResponse(JsonRecord):
    schema = 'ftrsi.inference-response.v1'
    request_id: str
    response_id: str
    model: str
    output: str
    input_tokens: int
    output_tokens: int
    finish_reason: str

    def __post_init__(self):
        require_identifier(self.request_id)
        require_identifier(self.response_id)
        if any(type(value) is not int or value < 0 for value in (self.input_tokens, self.output_tokens)):
            raise ValueError('Invalid token accounting')
        if not isinstance(self.output, str) or not self.finish_reason:
            raise ValueError('An inference response needs output and finish reason')


class Transport(Protocol):
    async def send(self, request: InferenceRequest) -> InferenceResponse: ...


class RecordedTransport:
    """Return local responses only when id and full request hash match."""

    def __init__(self, recordings):
        self._recordings = dict(recordings)

    async def send(self, request):
        expected, response = self._recordings[request.request_id]
        if content_digest(request) != expected:
            raise ValueError('Recorded request identity mismatch')
        return response


@dataclass(frozen=True)
class BudgetLimits(JsonRecord):
    schema = 'ftrsi.runtime-budget.v1'
    requests: int
    input_units: int
    output_tokens: int
    timeout_seconds: float
    retries: int = 0
    tool_calls: int = 0

    def __post_init__(self):
        from math import isfinite

        if any(type(value) is not int or value < 0
               for value in (self.requests, self.input_units, self.output_tokens, self.retries, self.tool_calls)):
            raise ValueError('Budget counts must be nonnegative integers')
        if type(self.timeout_seconds) not in (int, float) or not isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError('Timeout must be finite and positive')


class OfflineRuntime:
    provider = 'recorded'

    def __init__(self, transport: RecordedTransport, limits: BudgetLimits, *, ledger=None):
        if type(transport) is not RecordedTransport:
            raise TypeError('The offline runtime accepts only a recorded transport')
        self.transport, self.limits, self.ledger = transport, limits, ledger
        self.requests = self.input_units = self.output_reserved = self.tool_calls = 0
        self._request_ids, self._response_ids = set(), set()
        self._lock = asyncio.Lock()

    async def infer(self, request):
        async with self._lock:
            if request.request_id in self._request_ids:
                raise ValueError('Request ID has already been used')
            self._request_ids.add(request.request_id)
            size = len(request.prompt.encode('utf-8'))
            for attempt in range(self.limits.retries + 1):
                if (self.requests >= self.limits.requests or self.input_units + size > self.limits.input_units or
                        self.output_reserved + request.max_output_tokens > self.limits.output_tokens):
                    raise RuntimeError('Offline request budget exhausted')
                self.requests += 1
                self.input_units += size
                self.output_reserved += request.max_output_tokens
                try:
                    async with asyncio.timeout(self.limits.timeout_seconds):
                        response = await self.transport.send(request)
                except TimeoutError:
                    self._record_attempt(request, attempt, 'timeout')
                    if attempt == self.limits.retries:
                        raise
                    continue
                except (KeyError, TypeError, ValueError):
                    self._record_attempt(request, attempt, 'invalid_recording')
                    raise
                if (not isinstance(response, InferenceResponse) or response.request_id != request.request_id or
                        response.model != request.model or response.response_id in self._response_ids or
                        response.output_tokens > request.max_output_tokens or response.input_tokens > size):
                    self._record_attempt(request, attempt, 'identity_or_budget_mismatch')
                    raise ValueError('Recorded response identity, model or usage mismatch')
                self._response_ids.add(response.response_id)
                self._record_attempt(request, attempt, 'truncated' if response.finish_reason == 'length' else 'ok', response)
                return response

    def consume_tool_call(self):
        if self.tool_calls >= self.limits.tool_calls:
            raise RuntimeError('Offline tool budget exhausted')
        self.tool_calls += 1

    def _record_attempt(self, request, attempt, status, response=None):
        if self.ledger is None:
            return
        details = {'provider': self.provider, 'model': request.model, 'request_id': request.request_id,
                   'request_hash': content_digest(request), 'status': status, 'retry_count': attempt}
        if response is not None:
            details.update(response_id=response.response_id, response_hash=content_digest(response),
                           input_tokens=response.input_tokens, output_tokens=response.output_tokens,
                           finish_reason=response.finish_reason)
        event_id = content_digest((request.request_id, attempt))
        self.ledger.append(event_id, 'inference', details=details)


class WorkspaceSandbox:
    """Private temporary storage for trusted callbacks, with explicit isolation scope."""

    isolation = 'private_workspace'

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    async def run(self, callback, *, timeout_seconds):
        with tempfile.TemporaryDirectory(prefix='task-', dir=self.root) as directory:
            async with asyncio.timeout(timeout_seconds):
                result = callback(Path(directory))
                if not inspect.isawaitable(result):
                    raise TypeError('Sandbox callback must be asynchronous')
                return await result
