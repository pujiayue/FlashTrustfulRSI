# Optional shared CNY gate prototype

This is a local future-run prototype, NOT enabled for job03. It adds no defaults,
new API calls, credentials, uploads or wider token budgets. The existing
DebugBudget still applies independently. Base da94ca3.

## Implemented

`CashScope` creates an explicit immutable owner scope, registers child job IDs,
and constructs bound `DeepSeekProvider`s. The provider persists the scope binding
in its existing settings; reopening that run without its scope rejects. Registered
jobs share one SQLite sum and immutable cap across processes/threads. Missing
ledger, changed settings and unknown job reject; no alternate-ledger fallback.

Every request reserves 1,048,576 * 2,000 nano-CNY plus max_tokens * 8,000 nano-CNY.
The fixed context bound is the caller-supplied official Flash 1M context contract,
using 1,048,576 conservatively rather than 1,000,000; price assumptions are miss
CNY2/M, cache hit CNY0.04/M, output CNY8/M. `max_tokens` is limited to 32,768 and
also the existing (possibly narrower) per-job output limit. Integer-only billing.
Contract assumptions must be reverified against official pricing/model docs when
activating a future scope; changing model/pricing requires a separately reviewed
contract, not dynamic worker settings.

Admission uses BEGIN IMMEDIATE and FULL synchronous SQLite. Reservations are
committed before network. Only a complete valid terminal response with exact
cache partition and bounded usage releases the difference. Pending, transport
failure, invalid response and missing usage retain the entire reservation. A
crash can overreserve, never silently refund or redispatch. Identical terminal
receipts are idempotent; conflicting receipts and duplicate response identities
halt globally. Overreported usage also halts even if the response is otherwise
invalid. Halts are committed before errors are raised. Previously validated
local replay does not dispatch again. Outstanding in-flight calls retain their
previous reservation; a halt cannot undo vendor charges already incurred.

## Offline validation

11 new tests pass: integer settlement/replay, invalid cache usage, global halt
across reopen, duplicate receipts, multi-thread and multi-process shared totals,
unknown jobs/settings conflicts, bound-provider replay, transport/invalid failures,
invalid-response overruns and actual abrupt process exit after reservation.
Full local suite: 173 run, 140 passed, 33 optional skips. All provider responses
were offline fixtures. No real API credential was used or persisted.

This is not exhaustive crash-point or OS durability certification; crash-after-
network behavior is conservatively pending and still requires deployment testing.

## Remaining activation blocker: launcher-wide authority

A bound provider cannot opt out within the same local run, and all providers
created through one scope share its cap. But the legacy provider remains available
for old token-only experiments. No existing launcher is changed to require this
scope for every new child or recovery job. Thus this prototype must NOT be described
as an unbypassable account-wide or all-new-job cap. A future explicit CNY-controlled
launcher must owner-create/register the scope, inject it into every provider,
retain the key only in that authority and reject any legacy/unbound dispatch path.
Until that integration and exhaustive route tests exist, do not activate this as
the user's financial safety boundary or widen the current token budget.

The cap covers compliant model usage at the frozen upper prices. It does not
promise to recover vendor erroneous charges or cover unrelated account usage.
