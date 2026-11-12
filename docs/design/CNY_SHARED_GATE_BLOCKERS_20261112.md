> Historical initial review below. A subsequent **opt-in local prototype** is
> implemented in `cny_budget.py` following the caller-supplied official 1M
> context-bound assumption (1,048,576 tokens). It reserves the entire input
> context, not bytes+framing. See `CNY_SHARED_GATE_PROTOTYPE_20261112.md` for
> validation and remaining activation blockers. Nothing is enabled in job03.

# Shared CNY reservation gate: design review, NOT IMPLEMENTED

Base reviewed: da94ca3, `src/flashtrustfulrsi/deepseek_debug.py`.
No API calls, credential reads/writes, remote uploads or changes to running job03.
This document does not activate a new budget or loosen any existing token cap.

## Decision

A SQLite gate can reliably enforce a sum of *reservations*. It cannot, on the
current evidence, strictly guarantee a total vendor charge no greater than CNY20.
The requested `UTF8 payload bytes + framing` upper bound is not a documented
vendor contract. A server may add template/special/tool/reasoning tokens not
bounded by that formula. Checking an over-reservation bill only after the reply
stops future requests but cannot undo that request's already incurred charge.
No strict-cost implementation is claimed or activated.

A second unresolved boundary is run-scope identity. An optional provider argument
or a configurable database path alone cannot prevent a sibling job from using a
new ledger or falling back to the old provider. Enforcement must reside at the
single owner-side transport boundary, not only inside a worker-selected provider.
All new jobs in that approved scope must use that boundary; workers must never
receive the API credential or a transport route around it. This is not account-
wide spend control and cannot cover other users/processes using the same account.

## Observed current implementation limitations

- `_invoke_body` reserves `len(serialized_request.encode()) + 4096` input tokens,
  with no proven template or tokenizer upper bound.
- `_reported_usage` accepts nonnegative prompt/completion integers only. It does
  not validate cache hit/miss partition, completion <= request max_tokens, or
  prompt <= reservation.
- `_totals` coalesces reported usage even for failed/invalid responses. `_usage`
  runs before `_validate`, so an invalid completion with small reported usage
  can reduce its accounted reservation. A cost gate must not replicate this.
- Each provider has one directory/job ledger. Separate directories have separate
  budgets, so a per-provider cap is not a shared run-scope financial cap.
- Pending attempts are not automatically retried, a useful invariant to retain.

These observations do not retroactively alter the frozen job03 configuration or
prove that its actual charges exceed its budget.

## Proposed future design (requires blocker resolution before activation)

Pricing supplied for this design: cache miss CNY2/M, cache hit CNY0.04/M,
completion CNY8/M. Verify vendor endpoint/model, effective dates and the upper
price schedule at activation. Never trust prices or credits from worker messages.

Use integer nano-CNY units (1 CNY = 1,000,000,000 units): miss token 2,000,
hit token 40, completion token 8,000. CNY20 = 20,000,000,000 units. All operations
use integers; reject booleans, negatives, overflow-risk values and floats.

One private owner-created ledger per explicit immutable run-scope, and a single
transport authority. Freeze scope ID, model, endpoint, verified pricing digest,
budget, admission policy and token-bound version in settings. Existing settings
must match exactly; never create an alternate ledger on mismatch. Each child job
is registered in that scope. Every dispatch path, including tiebreakers and
recovery/new-job routes, must carry the owner binding; missing binding rejects
before network. Optional feature means a separate explicitly chosen future scope,
not permissive fallback inside a cost-controlled scope.

Schema sketch:
- scope(scope_id, immutable_settings_json, halted_reason)
- calls(job_id, call_id, request_hash, reserve_input, reserve_output,
  reserve_units, accounted_units, state, response_id, receipt_hash, validated_usage)
- unique(job_id, call_id), unique(response_id) when populated

Admission `BEGIN IMMEDIATE`: verify scope not halted and caller job registered;
check existing identity, return only a validated stored terminal result (never
redispatch replay); mismatching payload rejects; pending/unknown rejects; then
compare SUM(accounted_units) + worst-case reservation against immutable cap and
insert pending reservation atomically. Commit with synchronous FULL before send.
Dispatch exactly once. A transaction protects the cap across threads/processes;
all provider variants must use the same admission function and ledger.

Reservation: verified input upper bound * 2000 + max_tokens * 8000. Until a strict
input bound is available, the byte+framing estimate may be diagnostic only. An
alternative is reserving a contractually guaranteed entire model context maximum
per request; usefulness/cost may be poor and context/output accounting must also
be verified. A vendor-enforced total spending limit would provide an independent
hard ceiling; availability and semantics are not currently verified.

Settlement `BEGIN IMMEDIATE`: accept only complete, validated terminal response
with immutable request/response identity, valid tool contract and exact integer
usage. Require hit + miss == prompt, completion <= reserved output, prompt <=
reserved input; cross-check total_tokens if present. Compute actual units using
the frozen price upper bound, require actual <= reservation. Compare the complete
receipt hash for replay; changed receipt or duplicate response across requests
halts globally, preserving reservation. Invalid/partial/missing usage never frees
reservation. Valid terminal success atomically stores receipt and actual units.
The provider must not return success before durable settlement.

For reported usage exceeding any reserved component: retain the full original
reservation, persist a global halt in a committed transaction, then raise. Do not
raise *inside* an uncommitted transaction and accidentally roll back the halt.
Record the excessive bill separately as liability; do not claim the reservation
still upper-bounds real spend. Already dispatched concurrent calls cannot be
cancelled with certainty, but must retain their existing reservations.

Crash before send, crash after send, timeout, HTTP failure, incomplete JSON,
invalid identity, or crash before settlement: reservation remains charged against
the local cap indefinitely until independently reconciled. No automatic retries,
TTL release, startup reset or recovery-job rebilling escape. A crash after durable
settlement must replay the saved result without dispatch. Owner reconciliation
would need an explicitly scoped audited operation, not an automatic refund.

## Required tests before claiming implementation

1. Two processes and multiple threads, barriers at admission: total reserved units
   cannot exceed cap; different job IDs share the same scope cap.
2. Kill worker before/after send and before/after commit: pending reservations
   persist; reopened clients neither refund nor resend.
3. Missing usage, cache partition mismatch, bool/float/negative usage, excessive
   prompt/completion, unknown price identity, malformed/truncated response: no
   refund; over-reservation persists global halt across reopen and sibling jobs.
4. Same request replay returns exactly stored valid result, no transport call;
   changed payload/receipt and duplicate response ID cannot settle twice.
5. Settings/path mismatch, unknown child job, unbound legacy constructor and
   alternate dispatch routes fail closed within the cost-controlled launcher.
6. Concurrent valid settlements release only reservation minus validated actual;
   integer boundary checks at exactly cap and one unit over.
7. Freeze and independently verify the vendor token-bound contract. A synthetic
   server returning bytes+framing+1 prompt tokens is enough to show why a
   post-response overrun halt alone does NOT establish a hard financial ceiling.
8. Existing token/request/per-call gates remain in force; enabling a CNY gate
   must not silently widen any limits or resume an old experiment.

No executable cost gate or passing-test claim accompanies this design. The
remaining blockers are token/cost upper-bound assurance and enforced shared
transport scope, not SQLite arithmetic alone.
