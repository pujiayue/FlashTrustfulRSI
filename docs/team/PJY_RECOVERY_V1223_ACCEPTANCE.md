# PJY 开发验收 v1223

源组合状态冻结于北京时间 2026-12-03 03:20。模型为 DeepSeek 官方 `deepseek-flash`。

**2,410/3,367 个源组合完成开发小跑，其中 FlashRSI 原生 1,944/2,730。340 个待修、532 个待首次验收、2 个运行中、83 个结构性不适用。** 25,343/44,313 行组件已通过，348 个源组合具备全部适用组件证据。自 v1216 新增 2 个源组合及 173 行组件通过。旧通过均保留。

## 新增源组合和真实分数

两个新组合都用同一题 DeepSearchQA 开发留出，每个组合共执行 5 次。两者各自的初始版和选中版是同一快照。分差记录为执行波动。10 次的原生准确率均为 0。

| DeepSearchQA × ModularRSI | 初始版 F1（两次） | 选中版 F1（两次） | 独立无更新 F1 |
|---|---:|---:|---:|
| Hermes | 0.8000、0.9091 | 0.9091、0.3077 | 0.9091 |
| Pi | 0.9091、0.9091 | 0.9091、0.9091 | 0.9091 |

Hermes 的历史续跑复用 93 条原尝试，新增 682 次官方成功请求。5 次留出的封存独立裁判回复均可零调用重判。Pi 的完成回执记录 823 次官方请求。完整的逐题分数和轨迹路径、哈希在 `逐题原生分数与轨迹.csv`。

## 只读指标复核

从 53 个封存的真实运行中，核对复用前的原生判分、快照及任务 ID，复算 PACE、SAGE、SGM 各 53 项。三项共 159 行，新增模型调用 0 次。SAGE 空分母保留为空。五篇门控只做指标统计。

`已复核独立配对门控指标.json` 保留原先未计算的状态、新计算值、原始结果哈希及两臂轨迹。原 `metrics-long.csv` 保留历史测量。

## 剩余缺口

EvoPrompt × Codex × EvoAgentBench 推理子集在零调用复放中匹配 66/71 条原请求。第 67 条仍与归档不一致，该组合保留待修。 OpenClaw × ModularRSI × DeepSearchQA 及 Claude Code × DarwinX × BrowseComp 在封存时仍在运行。只按后续真实终态更新。SEABench 官方冻结标注缺失仍是外部阻塞。

源组合通过表示开发小跑的原生执行、选版和冻结留出链路走完。任务 0 分、退步和错误单独保留。全量 Benchmark 正式实验尚未启动。

147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1223/public/`。离线回归分别使用 FlashRSI `8567c65`、`560f02d`，各 556 项，其中 544 项通过、12 项跳过。


## 改动与复核入口

- `src/trustrsi/metrics/t1/gate_audit.py::_paired_inputs` 对已绑定原生判分和独立来源的恢复臂允许计算 PACE、SAGE、SGM。缺失独立来源、训练和留出未隔离、非二元原生分仍不出指标。此入口只读取证据。
- `src/trustrsi/integrations/flashrsi/appworld_receipts.py::completed_appworld_holdout_arms` 中的 AppWorld 专用核验采用原 manifest 的回合上限。两个相关历史运行的回执已用修正版本复核。
- 原始轨迹保存在 147 各作业的 `runs/` 目录。优先核对 `runner.exit`、`result.json` 和账本中的有效回执。在途作业或状态未知请求各自保留，续跑前核对已结算请求并从原预算扣除已用额度。
- Codex 第 67 条比较定位到相同工具调用的轮询输出分块差异。两条输出分别有 21、27 行。对应完整终端行为仍需核验，继续保留原失败。
