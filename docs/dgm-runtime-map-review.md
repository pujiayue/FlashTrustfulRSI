# Optional DGM per-task runtime map (local integration only)

No image build/runtime receipt has been produced for this candidate. The checked-in `configs/runtime-plans/dgm-three-task-map-pending.json` is intentionally **blocked**, not an accepted environment. No upload, build, API call, new experiment or job03 restart was performed.

## CLI and frozen manifest

`dgm_swe_loop --task-runtime-map FILE [existing required arguments] --plan-only` loads exactly the same three frozen development task IDs. It prints a frozen `task_runtime_map` field including map byte hash, per-task config, derived image IDs, receipt content/hashes, blocked reasons and evidence scope. Omitting the flag leaves the previous condition and manifest fields unchanged.

Each row must have exactly `config`, `derived_image`, `receipt`:
- config validates the fixed dual-interpreter contract. Its controller image equals `--image-agent` and donor image equals this task's original `--image-train` / `--image-heldout-*` scorer image.
- derived_image is null pending build, or a full local immutable sha256 ID. It must differ from the controller/all official scorer images and all other task derived images.
- receipt is null pending verification, or a relative file inside the map directory. Missing/incomplete receipts block execution. Wrong identities/hash mismatches fail loading; extra/missing task IDs fail closed. Merely entering an image string never marks a runtime accepted.

Before creating the provider or job directory, actual execution checks receipt completeness and confirms each derived image exists locally at exactly its frozen ID. It never pulls or builds an image. During each task invocation, existing dual-runtime preflight still checks the real interpreter, packages and current source origin before agent calls. Each invocation writes its runtime config, derived image and adapter hashes.

Only `evaluation` uses its task-derived image/config. Meta-agent editing still uses the original controller image, and official SWE scoring still uses the original per-task scorer image. Search/selection, task definitions, scoring and heldout access policy are unchanged. These known tasks are development evidence, not fresh unseen data.

## Receipt v1 requirements

A receipt must bind:
- schema `ftrsi.dual-runtime-receipt.v1`, task_id, controller_image, donor_image, derived_image;
- config_sha256 from `dgm_runtime_map.digest(config)` (canonical JSON);
- dockerfile_sha256 of `dual_runtime.dockerfile(config)` UTF-8 text;
- task_base_sha256 of the frozen answer-free base archive;
- checks exactly `offline_build`, `sandbox_isolation`, `controller_python312`, `task_python39`, `real_dependencies`, `candidate_source_origin`, `pytest_collection`, `negative_preflight`, each Boolean true;
- nonempty evidence_files mapping relative artifact filenames to SHA-256, each reread and matched.

These are local preparation attestations, not signed provenance or an independent proof that arbitrary evidence text is truthful. Reviewers must inspect the actual build, sandbox, import and pytest/preflight-negative reports before producing an accepted receipt. The loader hashes those bytes so later tampering is rejected; it cannot infer the correctness of arbitrary report contents. Status is deliberately `receipts_complete_pending_live_image_check`, not `validated` or formal-ready. Runtime import preflight is separate and still mandatory.

## Optional output compatibility

Each config may explicitly set pytest_report_all true to request `PYTEST_ADDOPTS=-rA`; the template keeps false. It changes reporting only. It does not fix tail truncation, stale report selection or final-patch/report binding. Those remain distinct acceptance gates. A new derived configuration must use a new job and evidence root, never resume job03 or merge outcomes into prior condition reports.
