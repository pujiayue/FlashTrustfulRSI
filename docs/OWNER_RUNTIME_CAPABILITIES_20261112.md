# Selected runtime capability preflight

This development-only change checks the actual native `Task.env` values loaded
from every selected source/audit pool before a provider can be created. It does
not add another FlashRSI registry or certify unexecuted registry combinations.

- `compose plan` now returns `runtime_capabilities`, including actual environment
  counts and specific blockers.
- The bounded CLI runtime currently binds supplied-context MiniAgent and Claude
  Code. Other inherited harnesses, non-context benchmark modes, missing/other
  task environments, and empty pools are explicitly blocked.
- `compose run/evaluate` rejects these blockers before creating the run directory
  or constructing a model provider. `recipes prepare` rejects blocked plans.
- `preformal.selected_recipe_prepared` now additionally requires compatible
  loaded task environments. Zero-call registry entries no longer imply runtime
  execution evidence.
- Independent audit task IDs must be unique. The reserved `source` pool cannot
  be shadowed by an audit. The Python `TrustSession.audit` API rejects unsafe,
  duplicate or empty output names before saving snapshots.

## Validation

Local full suite: 126 tests run, 103 passed, 23 optional tests skipped. The selected
composition suite: 20 run, 15 passed, 5 optional tests skipped. No model requests.
Adding the pinned native FlashRSI checkout locally enabled 16 of the 18 then-existing
composition tests; 2 failed at import because this Mac's existing venv lacks
`filelock`. This is an environment blocker, not a successful native-runtime claim.
The integrated 147 candidate should rerun native tests using its existing pinned
method-site and source checkout before declaring runtime acceptance.

## Scope accounting

Already developed: generic native registry inheritance, observer/pairing and
frozen independent evaluation, bounded MiniAgent/Claude Code supplied-context
bindings, immutable official developer recipes and no-call cache re-audit.

Remaining integration: concrete selected environment-aware benchmark/harness
bindings and native domain-level smoke tests require their actual runtime and
assets. There is no evidence for all 13 × 30 × 7 combinations. Broadening runtime
support is different from reimplementing upstream registries.

Formal data/splits, multiseed schedules, budget-matched effects and paper-level
statistics are separate formal-experiment work; this change does not start them.
SEABench's missing official 480-graph labels remain an external asset blocker.

## Fail-closed follow-up

`recipes.protocol_plan` now accepts compose plans only when a dictionary-valued
`runtime_capabilities` has exactly `status=supported_by_bounded_runtime`.
Missing, null, malformed, unknown and blocked capability reports all fail closed,
including a blocked report without a blockers field. Other developer protocols
retain their original plan contract. Full local suite: 127 run, 104 passed,
23 optional skips; zero model requests.

The pinned native `flashrsi/core/benchmark.py` declares `Task.env: str | None`
and its dataclass constructor explicitly rejects all other types. A direct
source-module check (without importing optional runners) accepted `None`,
`supplied_context`, `hotpotqa_fullwiki` and a native path string, and rejected
list/dict/integer/boolean values (eight assertions). The selected QA loaders
(NQ, SearchQA, TriviaQA, HotpotQA context, MuSiQue, 2Wiki) emit the literal
`supplied_context`; environment-dependent loaders use other strings (for example
HotpotQA fullwiki and SWE image identifiers). Thus string equality is consistent
with the pinned native contract, not a guessed enum or object representation.
This isolated type-contract check is not a native harness execution claim.
