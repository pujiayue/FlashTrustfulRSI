# Selected DGM launcher cash binding and stopped-ledger recovery

This change is local only. It does not modify frozen job03, run models, upload
code, or create a persistent usable live scope. It supersedes the prototype's
launcher-integration blocker for the selected `dgm_swe_loop` entry only.

## Compatibility change

The real `DeepSeekProvider._send` now requires a bound, ready CashScope before
constructing any HTTP opener. Old live entry points that do not bind a scope are
blocked, not runnable. Plan-only paths and previously stored validated response
replay can remain offline; replay never redispatches a paid request. Mock transports
in offline tests do not represent live entry readiness. No blanket claim is made
that other legacy launchers have been integrated.

Selected `dgm_swe_loop` requires explicit `--cash-scope`, `--cash-scope-id`,
`--cash-cap-units` and `--cash-import-digest`. It opens existing only, never creates,
registers a replacement scope, resets a ledger or falls back to token-only. The
ledger location is fixed to `ROOT/runs/cash-scopes/dgm-approved-20cny-job03`
and scope identity to `dgm-approved-20cny-job03`; a new job cannot choose a new
scope path to reset the same approved budget. The cash cap cannot exceed 20,000,000,000 nano-CNY (CNY20). The required source digest
is pinned to the reviewed job03 final ledger. Missing/incomplete imports,
unregistered new job, missing DB or different scope settings reject. Plan-only
reports the cash blocker rather than claiming live readiness. Every selected
actor/diagnostic/tiebreaker goes through the same existing DGM provider path.

## Owner preparation and import

An owner must separately create one private CashScope with the approved identity,
cap and `required_imports=[reviewed_digest]`. This is NOT done by the launcher or
by any child. Before importing, verify the previous job has stopped and obtain a
consistent standalone SQLite backup including its WAL. `inspect_legacy` requires
an exact file digest, no sidecar WAL/SHM/journal, SQLite integrity, official
model/endpoint/scope, consistent request hashes/reservations and complete valid
successful receipts. It validates cache partition and reported columns. The owner
compares its entire summary with the independently reviewed final inventory.

`import_legacy` checks that exact summary, then imports every successful and
unknown attempt plus its marker in one BEGIN IMMEDIATE transaction. Any exception
or process exit before commit rolls back the entire import. No partial marker
can unlock live admission. A repeat import validates the existing imported rows
and is a no-op; changed rows/digest/source job reject rather than reset. New jobs
share the imported liabilities and remaining balance, not a fresh cap. An unknown
attempt retains the full context+max-output reservation, regardless of incomplete
old reported fields. This is not a merchant-bill refund or reconciliation.

Owner registration of the future job is explicit. Only after the import and job
registration does the selected launcher become scope-ready. Scope readiness is
not experiment approval; it does not remove the other scientific/readiness gates.
The generic scope APIs do not constitute protection from an owner deleting or
forging local files, bypassing this software or using an account elsewhere.

## Actual job03 read-only verification

Snapshot SHA256:
`83511521db93f1ee24a173b3712323f99f1bf9ba6712024992ccb1e6f791a07e`

Read-only inspection and actual import into a temporary offline scope succeeded:
- Job `dev-dsflash-dgm-swe-loop-03-compat`: 503 attempts, 502 success + 1 pending.
- Successful prompt 7,510,265, completion 97,907; hit 7,170,432 + miss 339,833.
- Successful upper-price units: 1,749,739,280 (CNY1.74973928).
- Unknown full reservation: 2,129,920,000 (CNY2.12992).
- Total accounted: 3,879,659,280 (CNY3.87965928).
- Duplicate import was a no-op. The temporary scope was removed after checking.

Original snapshot unchanged; no persistent new live scope saved. These are
usage-based conservative liability calculations, NOT a verified merchant bill.
The unknown was not released. No automatic retry/continuation was started.

## Validation and remaining limits

21 cash/import offline tests pass. The 10 new importer/launcher tests cover 502+1
rows, process death inside import transaction, repeated import, bad digest/summary,
sidecars, missing DB with no recreation, two new jobs sharing the imported cap,
real-send rejection before HTTP for absent/unimported/missing/unregistered scope,
cap widening rejection, and validated legacy cache replay without dispatch.
Full suite: 183 tests, 150 pass, 33 optional skips. Existing unrelated full-suite
ResourceWarnings remain; the isolated 21 cash tests report none.

No remote deployment, actual paid call, vendor invoice verification or formal
experiment was performed. Contract assumptions remain fixed official Flash 1M
context and the approved upper prices. Vendor overbilling cannot be reversed by
this software; reported overruns freeze scope without releasing reservations.

## Integrated review hardening

The approved scope root is anchored to the specific 147 owner repository, independent of CLI `--root`. Moving an experiment checkout cannot select another ledger for the same approval. This is deliberately an owner-specific development launcher, not a portable account-wide spending service. Tests substitute only a temporary approved root. Explicit scope creation also refuses an existing directory whose ledger disappeared, instead of silently recreating the spent budget. It does not protect against an owner deliberately forging/deleting all files.
