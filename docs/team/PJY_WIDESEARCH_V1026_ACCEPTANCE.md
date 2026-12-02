# WideSearch × EvoHarness × MiniAgent：快照之后的完成回执

该组合已通过只读终态核验，尚未纳入 `report-pjy-progress-v1023` 的完成数。MetaHarness 仍须单独检查，不能由此推断通过。

| 项目 | 真实结果 |
|---|---|
| 模型与请求 | DeepSeek 官方 deepseek-flash；95 次目标/worker 请求、43 次独立判分请求，共 138 次。 |
| 原生循环 | 原生候选生成、选版与接纳检查点完成，初始和选中为不同快照。 |
| 冻结留出 | 一条题 `ws_en_016`；初始两次、选中两次、无更新一次、检查点一次。 |
| 主指标 | 六次原生 `score` 均为 0；评估链路完成，任务未达成功标准。 |
| 补充指标 | 选中版两次行级 F1 为 0.6、0；保留原值，不用 F1 替换主分。 |
| 适用结论 | 证明该单题开发配方可运行，不是全量 Benchmark 成绩，也不证明更新有效。 |

147 根目录：`/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/`。

- 完整轨迹、判分和账本：`pjy-native-widesearch-editors-v1019/runs/dev-dsflash-compose-evo-harness-miniagent-v1019/`。
- 严格终态核对：`widesearch-evoharness-terminal-v1026.json`，由 `collect_batch` 核验官方回执、各臂轨迹、快照和指标后生成；新增模型调用 0。
- 本地增量：`outputs/TrustRSI_PJY_双状态验收_2026-12-02/increment-v1026/`，含结果 JSON、说明和 SHA-256。

五篇门控仅计算指标，没有启动正式实验或攻击任务。
