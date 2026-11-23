# FlashTrustfulRSI vNext Phase 0–4 验收

开发分支为 `dev/vnext-phase0-4`。本轮从团队 147 共享版本 `222bdee` 出发。其父提交 `235828c` 对应历史 AIME 开发证据。开发验收在本地离线执行，模型调用为零。

## 实际目录和调用关系

```text
src/flashtrustfulrsi/
├── api.py, cli.py
├── core/
│   ├── contracts.py                  Evaluator、Intervention、TaskOracle、HarnessBinding
│   ├── plugins.py, registry.py        PluginSpec、Services、原有 entry point
│   └── capabilities.py, taxonomy.py
├── integrations/flashrsi/
│   ├── adapter.py, version.py, compatibility.py
│   ├── algorithms.py, harnesses.py, benchmarks.py
│   └── events.py, snapshots.py, records.py
├── experiments/
│   ├── commands.py                    compose 参数与分派
│   ├── configs/compose.py             开发配置、分片边界和哈希
│   └── runners/compose.py             原生合作者、生成计划、运行资源
├── protocols/
│   ├── session.py, frozen.py, holdout.py, retry.py
│   ├── studies/                       repeatability.py、budget.py
│   └── study.py                       旧导入转发
├── metrics/
│   ├── common/                        原生配对分数
│   ├── t1/                            涨分、检查点、迁移、覆盖、稳定性、成本
│   ├── t2/                            风险配对、已有 AgentBreeder 统计
│   ├── t3/                            已有 AgentDojo 评估
│   └── t4/, t5/                       后续指标入口、证据要求
├── benchmarks/, harnesses/, attacks/, defenses/, gates/
├── evidence/                          原有溯源、T1 报告与回放
└── legacy/                            现有研究入口、运行时与兼容层
research/templates/                    论文集成卡
examples/plugins/template/             三种离线扩展示例
tests/{compatibility,contract,integration,replay}/
```

```mermaid
flowchart LR
  CLI["compose CLI"] --> Commands["命令分派"]
  Commands --> Runner["配置校验与原生运行组装"]
  Runner --> Session["TrustSession.evolve / audit"]
  API["Python API"] --> Session
  Session --> Adapter["FlashRSIAdapter"]
  Runner --> Adapter
  Adapter --> Native["FlashRSI 原生算法、Agent、Benchmark、Snapshot、Trajectory"]
  Session --> Audit["冻结留出评估"]
  Audit --> Evidence["轨迹、快照、回执"]
  Evidence --> Replay["原生评分复算"]
  Replay --> Adapter
  Audit --> Plug["PluginSpec → 被动指标与报告"]
  Replay --> Plug
  Evidence --> Studies["跨运行稳定性、同预算对照"]
```

适配层使用 `from_environment(expected_commit=完整提交)` 核验实际导入的签出。顶层构造、快照、轨迹和事件方法委托给已有子适配器。同一套工厂支持两个原生版本，默认 compose 固定版本校验保持生效。新代码通过适配器访问私有原生接口。17 个历史文件的既有私有依赖逐项登记，并由测试检查有无新增。原生决策、事件顺序、父子快照、轨迹 schema 与历史证据校验沿用原实现。[基线和导入盘点](00_CURRENT_STATE.md)

`TrustSession` 负责独立准备留出、监听原生进化、审计冻结快照和保存结果。直接调用 `audit()` 仍只评估给出的快照。命令解析、开发配置、Provider 与执行环境组装移到 `experiments/`。旧 `composition` 模块仍引用原来的会话模块身份，并转发旧命令和预检入口。旧 `metrics.t1`、`protocols.study`、`benchmarks.holdout` 等路径继续返回对应的新实现。

## 两版离线验收

| FlashRSI 实际提交 | 算法 / Benchmark / Harness | 基线 | 迁移后 | 默认 compose |
| --- | --- | --- | --- | --- |
| `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f` | 13 / 30 / 7 | 258 通过，33 跳过 | 266 通过，33 跳过 | `plan` 成功，零模型调用 |
| `560f02dfaa415be808647ae4c70d149423879cba` | 14 / 31 / 8 | 258 通过，33 跳过 | 266 通过，33 跳过 | 保留固定签出校验，不能用于默认 `plan` |

33 项跳过是原有可选依赖或外部数据条件。两版均成功构造真实原生 OPRO、ACE、MiniAgent 与 HotpotQA，脚本化输入驱动一次进化和独立留出。原生选择接纳了更新，合成题的配对涨分为 1。测试同时读取无更新对照、原生检查点、轨迹和回执，验证了这两个算法共用同一冻结审计入口。

`compose --help`、`compose inventory`、`catalog`、`check` 的同版改动前后输出逐字节一致。默认版本 `compose plan` 的 23 个字段中，`adapter_sha256` 更新为迁移后的命令、配置、runner、Session 和评分桥的组合源码哈希，其余 22 个字段值一致。历史回执保留记录时的哈希。

## T1 历史数值对比

以下数量为单版上游结果。两版分别在迁移前后运行，使用同一证据包 `updated-real-evidence.tar.gz`，覆盖 14 种历史方法、28 次真实开发运行。

| 核对项 | 数据范围 | 迁移前后 |
| --- | --- | --- |
| 冻结审计 | HotpotQA、MuSiQue、AIME 2025 共 84 组，426 批独立执行 | 快照身份、集合、文件哈希一致 |
| 轨迹和判分 | 1,704 条 | 复算原生分数与归档一致 |
| 被动指标和报告 | 504 项 JSON 输出 | 所有字段值与归档一致 |
| Fragility 稳定性 | 42 组跨种子统计 | 均值、样本标准差、极差、种子和证据关联一致 |
| Rethinking 同预算对照 | 84 项对照 | 基于已有资源回执、选中分数及证据复算，全部一致 |

历史八项 T1 工作沿用原定义。同题配对、留出隔离、原生接纳、无更新对照、固定版重试和哈希规则保留。证据归档 SHA-256 为 `7df3bdb1dc3c03f54b0df71448cd855e5c161305190c3b33c2f150b6e809b946`。

## 扩展入口和验证层级

| 交付内容 | 状态 | 验证边界 |
| --- | --- | --- |
| 原生 Adapter、Session/compose 拆分、T1 迁移 | `implemented`、`unit_tested`、`contract_tested` | 两个 Git 签出，旧 API、CLI、配置与历史证据有回归。 |
| OPRO、ACE 共用 T1 审计 | `cross_method_verified` | 原生算法与 MiniAgent，脚本化输入，离线验证。 |
| 现有 T2/T3 评估器及 T4/T5 扩展位置 | `implemented` | 迁移已登记实现和兼容导入。论文级新增实现由集成卡逐篇推进。 |
| 指标、Benchmark、Harness 模板 | `unit_tested`、`contract_tested` | 发现同一 entry point，原生合成任务和绑定可离线执行，`FixedSubset` 判分可复查。 |
| 新 T2–T5 论文运行与正式试验 | `not_run` | 后续逐篇验收。 |
| SEABench 官方图和风险线程标注 | `blocked` | 依赖作者公开语料或已授权包。 |

`runtime_verified` 仅用于有具体运行环境和真实回执的工作。团队分工、论文卡和直接可执行的模板命令分别在附页。[团队开工单](../team/OWNERSHIP.md) · [插件开发指南](../extensions/ADDING_A_COMPONENT.md)

主库与模板在离线环境分别打成 wheel，并装入同一个临时环境。安装产物发现三个示例组件。测试通过公开工厂完成固定子集、原生 rollout 和原生评分，同时得到证据覆盖率 1/1。该样例只验证插件接口。

## Phase 5–7 的迁移影响

| 下一阶段 | 待迁移和可能影响 | 继续前应保留的回归证据 |
| --- | --- | --- |
| Phase 5 | 正式扩展 Benchmark/Harness 工厂、环境和能力证据。要保留原生评分、任务顺序、分片和环境重置。 | 两个原生版本及一个独立 Benchmark/Harness 组合，失败路径明确返回不可用。 |
| Phase 6 | 移动 Provider、Sandbox、预算和恢复模块会影响容器文件邻接、计划哈希和缓存身份。 | 当前容器入口邻接、源文件清单、预算与回执校验、旧轨迹 SHA-256 及离线读取。 |
| Phase 7 | 清理 `legacy` 与 `__path__` 可能影响旧 CLI、历史模块导入和序列化。 | 对每个入口单独迁移与验证，引入兼容代理后再评估清理。 |
