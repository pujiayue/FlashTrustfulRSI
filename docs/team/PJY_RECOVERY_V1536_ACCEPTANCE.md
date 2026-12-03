# PJY 开发验收 v1536

本版源回执封存于北京时间 2026-12-03 13:17。2,457/3,367 个去重源组合完成开发小跑，其中 FlashRSI 原生组合 1,987/2,730。326 个待修、500 个待首次验收、1 个运行中、83 个结构性不适用。

26,958/44,313 行组件通过。521 个去重源组合的全部适用组件证据齐全。比 v1520 新增 1 个源组合和 25 行通过。

| 组合 | 独立留出题数 | 原生分（初始／选中／无更新） | 新增官方成功请求 |
|---|---:|---|---:|
| GEPA × Claude Code × WorkBench | 1 | 1、1／1、1／1 | 69 |

六条旧源轨迹已沿用。五次独立留出的 correct 和 exact match 均为 1，非预期副作用为 0，五次采用同一快照。GUARD 按原生检查表复算，平均变化 0、退步扣分 0。REUSE 与 TRUST 缺少绑定独立配对的候选接纳证据，工作簿保留缺口。

| 来源基准 | 完成同预算对照 | 新增官方请求 | 对照双方留出分 |
|---|---:|---:|---|
| HotpotQA | 4 组 | 22 | 4 组均为 1／1 |
| MuSiQue | 4 组 | 22 | 4 组均为 0／0 |
| MATH | 3 组 | 16 | 3 组均为 1／1 |

每组的每个审计集仅一题，HotpotQA 的额外 MuSiQue 留出也保留原分和轨迹。复用进化和选版，只补固定版的开发重试。ACE × Codex × MATH 的旧配方缺少 Linux 容器隔离声明，预检拦截，未调用模型。全量 Benchmark 尚未运行。

τ³ Banking × ModularRSI × Hermes 已用零调用核验 4 条源轨迹和 2 次旧工作器执行，续跑将从第 3 次分析的缺失有效回复开始。BrowseComp × ModularRSI × MiniAgent 因容器中的轨迹目录丢失，停在工作器保存答案阶段。BFCL 的三条续跑仍达到原生工具上限，无独立原生判分。SpreadsheetBench2 的部分回复已封存，后续再次到达预算限制。HLE 独立开发切分、HarveyLab 原始双裁判和 SEABench 标注仍存在外部依赖。两版 FlashRSI 各检查 576 项，564 通过、12 跳过。

开发小跑只用官方 DeepSeek deepseek-flash。原生分和评估链路分别汇总。正式实验尚未启动，五篇门控只算指标。 147 封存目录 `/new_disk1/jiayue_pu/TrustRSI_team_dev/shared/pjy-matrix.wWJfRm/report-pjy-progress-v1536/public/`。已启用每半小时巡检。
