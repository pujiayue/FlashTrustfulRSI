# PJY BrowseComp-Plus 开发验收增量：v932

核验时间：2026-12-02。模型：DeepSeek 官方 `deepseek-flash`。范围：冻结开发样例，不是全量 Benchmark 或正式论文实验。

| RSI 方法 | Harness | 完整链路 | 独立留出题数 | 初始两次 success | 选中两次 success | 独立无更新 success | 成功官方调用 |
|---|---|---|---:|---|---|---:|---:|
| GEPA | Pi | ✅ | 1 | 0、0 | 0、0 | 0 | 116 |
| MetaHarness | Hermes | ✅ | 1 | 0、0 | 0、0 | 0 | 73 |
| MetaHarness | OpenCode | ✅ | 1 | 0、0 | 0、0 | 0 | 89 |
| RRSI | Claude Code | ✅ | 1 | 0、0 | 0、0 | 0 | 97 |
| SkillOpt | Claude Code | ✅ | 1 | 0、0 | 0、0 | 0 | 48 |
| ModularRSI | OpenCode | ❌ | 未完成 | — | — | — | 不作为完整验收计数 |

五个完成组合均保留初始快照，未观察到已接纳的不同快照。✅ 表示真实执行、原生判分和审计证据齐全；任务分为零，不能表述为任务答对，也不能表述为进化带来提升。同一题执行五次仍算一条独立留出题。

## 核验证据

147 证据根目录：

```text
/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/
  pjy-native-context-browseplus-next-run-v932/
    batch.json
    batch-result.json
    runner.exit
    v932-results.json
    runs/<job-id>/manifest.json
    runs/<job-id>/result.json
    runs/<job-id>/trust/*-executions.json
    runs/<job-id>/invocations/
```

`v932-results.json` 已逐项检查官方成功回执、开发模式、冻结配方与实际 manifest 一致、逐臂轨迹哈希，以及 initial×2、selected×2、frozen×1 的完整留出。五项通过、一项失败。它是本批次结果；全局新增数还要与其他分支的历史结果去重。

## 剩余问题

ModularRSI × OpenCode 的 `source-000007` 返回 `name '_OBSERVATION_LIMIT' is not defined`。失败前 Worker 生成的候选修改引用该常量；这不是缺失系统依赖。`source-000007/result.json` 和 `worker-000008/input.json` 保留候选失败及后续修复提示。旧适配层将原生失败轨迹作为异常上抛，整格未进入完整留出验收。

修复位于 `src/trustrsi/integrations/flashrsi/runtime/validation.py::isolated_candidate_error` 和 `runtime/container.py::bind_snapshot_harness`：只有源任务中不同于初始快照的候选，在调用模型前失败、没有输出、没有网关或已识别的环境错误时，才把原始 `status=error` 轨迹交回原生算法评分。初始版、留出评测、发生过模型调用的异常和预算错误继续阻止验收。该改动不会修改候选代码、伪造成功轨迹或改变原生判分。新回归测试与现有相关测试本地共 25 项通过；147 的 `repo-v976` 也通过新边界测试。此项目前仅完成离线修复，仍需封存前缀安全恢复和真实在线留出验收，不能改为 ✅。

ModularRSI × Pi 随后在 `pjy-native-context-browseplus-pi-v975` 完成真实验收。`runner.exit=0`，`v975-results.json` 严格核验一项完成、零项失败，313 次成功官方调用。初始、选中和无更新共五份独立执行回执，覆盖一条留出题，原生 success 都为 0；选中快照与初始快照相同。本项尚未计入 v974 的截止总数。

## v980：保留已完成源任务的候选失败恢复

恢复入口为 `src/trustrsi/integrations/flashrsi/browseplus_candidate.py::BrowsePlusCandidatePrefix`，继承已有 `InvocationPrefix`；环境路由在 `source_recovery.py::prepare_environment_prefix` 注册。恢复配置增加 `invocation_prefix.browseplus_candidate_prefix=true`，同时必须提供旧目录与 manifest SHA-256。当前仅接受已封存的 BrowseComp-Plus × ModularRSI × OpenCode 开发作业，不满足前提的组合直接报 invalid。

恢复器重新核对原始源任务、初始文件哈希、模型请求回执、检索记录和独立裁判请求与回复，并复算原生分数。已判分的源任务直接返回原始结果；已完成的编辑和复核回复走已有精确前缀重放。最后一次零模型调用的候选失败重新交回原生执行与接纳流程，不替模型修改候选，也不生成成功标签。

本地 27 项相关离线测试通过，147 的三项恢复边界测试通过。零调用预检确认可复用六次源任务、八次 Worker 执行和原有 115 次请求用量。错误题目、错误快照、被修改的证据文件和缺失的调用记录会拒绝恢复。

147 运行目录为 `pjy-native-context-browseplus-candidate-v980`，实现快照为 `repo-browseplus-candidate-v1`。作业已完成，`v980-results.json` 严格核验一项通过、零项失败，新增 **260** 次成功官方调用（其中 245 次目标／Worker 调用、15 次独立裁判调用）。`continued-browseplus-candidate.json` 核对六次源任务，`continued-prefix.json` 证明前 20 条原生事件完全一致、八次旧 Worker 执行被复用。原有 115 次请求没有重新提交。

该组合现为 **✅ 一条开发留出题的完整链路通过**。原生算法选中了不同于初始版的快照，并执行 initial×2、selected×2、frozen×1、checkpoint-1×1，共六次执行；各次 success、retrieval_recall、gold_recall 均为 0。不同快照证明更新与选版确实发生，但这个小样本没有能力提升证据。六次执行不是六条独立题。

终态后的只读核验和报告合并已排队在 `report-v981-pipeline.log`，等待确切的恢复进程结束后执行；该流水线不提交任何模型请求。

## DeepSWE 另一项首次验收

核对确认 AHE × OpenClaw × DeepSWE 的两份历史配方均未启动、没有模型调用。v982 零调用预检发现缺少 Harbor；保留该失败回执，v983 改用项目既有 `spreadsheet-deps-v1` 中的 Harbor 0.23.0 后预检通过。没有安装或改写其他用户的环境。

`pjy-native-context-deepswe-ahe-openclaw-v983` 首次小跑已失败，保持 ❌。源任务第一轮正常完成，候选随后把 `tools.py` 改出语法错误（第 831 行字典缺冒号）；`source-000002` 在模型调用前失败，环境包装层报 `Library task target did not finish`。已保存一次源任务、三次 Worker 执行和失败候选，后续需处理候选失败的原生评分／回退，并从这些封存证据恢复，不能整轮重复提交。此次仍为开发数据、官方 DeepSeek `deepseek-flash`，未启动正式实验。

## 报告合并

v930 和 v972 来自独立的报告分支，不能只按版本号或文件修改时间选一个当作完整进度。`report-union-v974` 已合并两边的批次路径，并加入本批 v932 后重新读取原始回执；失败历史不删除，已完成组合按方法、Harness、源 Benchmark 去重。截止该版共 2,385 项开发小跑完成、339 项待修复、560 项待首次验收、83 项不适用。该版没有包含刚完成的 v975，不能把批次通过数重复加进总数。
