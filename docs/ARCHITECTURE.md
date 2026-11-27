# 架构：FlashRSI为基座，五属性可信组件为扩展

[第一批组件后的当前架构与运行边界](architecture/ARCHITECTURE.md)

更新：2026-11-15。研究分类为T1–T5，旧T6归入T5；不重写历史运行文件。

这不是重新实现十三套RSI。FlashRSI负责候选提出、任务执行、原生评分与版本选择；本库围绕其实际Snapshot和Trajectory追加独立审计，只有明确选择的攻击/防御/gate才改变执行条件。

## 职责与接口

| 层 | 输入→输出 | 可以做 | 不可以做 |
|---|---|---|---|
| `integrations/flashrsi/` | 原生注册表、构造、快照、事件和轨迹编解码 → FlashRSIAdapter | 枚举和调用原生对象，隔离私有接口 | 复制原生算法、注册表或评分器 |
| core/types | AuditSpec与AuditContext | 封装before/after/controls/snapshots | 把保留测试标签交给优化器 |
| core/plugins | PluginSpec/Services | 描述kind、paper、T、stage、requires与factory | 注册就算验收 |
| core/registry | entry point→插件实例 | 冲突拒绝、惰性创建、能力前检 | 把gate/attack伪装成metric |
| environment插件 | Task→原生Agent.run→执行回执 | 为不同Harness复用同一任务环境与判分依赖；模型调用前prepare核对 | 用直接LLM请求代替Harness循环；把环境干预当作继承的RSI更新 |
| protocols/session | 已准备的Algorithm与独立工厂→封存审计结果 | 运行原生evolve，冻结版本后审计 | 擅改提案或接纳规则 |
| metrics | AuditContext→指标对象 | 计数、配对、统计；保留分母/错误 | 调模型、写状态、执行攻击 |
| attacks / defenses / gates | 明确实验条件+权限→干预回执 | 在已支持的hook处作用 | 假设每个Harness都有任何hook |
| benchmarks | Task/Trajectory→任务判定 | 补安全标签、保留原任务分数 | 把答错当安全违规 |
| harnesses | 环境/角色→隔离binding | reset、真实工具/记忆事件 | 虚构CoT或用日志替代原oracle |
| evidence | 原始轨迹/快照→校验/报告 | 唯一调用、文件SHA、来源与角色核验 | 将快照完整性写成无风险证明 |
| legacy | 历史入口→历史兼容行为 | 校准、复现、旧冻结作业的只读恢复 | 给新模块继续堆平铺脚本 |

runtime、defenses、gates目前部分为明确的扩展边界，不是已经全实现的调度/防护系统。当前真实容器/provider/AgentDojo运行桥仍在legacy；其内部文件邻接用于容器打包，因此没有为目录美观强拆坏运行环境。

## 依赖方向

`metrics → core/types`；`protocols → metrics + integrations + runtime服务`；环境任务层输出oracle，不能读独立留出答案给源算法。metrics/agentbreeder惰性调用旧的固定源码统计桥，是当前明确的迁移例外。新插件不得导入服务器调试runner。

纯指标可无模型、无Docker测试；真实运行仍依赖所选任务环境。工具库不会重复构建FlashRSI已有Benchmark/Harness，但新风险任务必须补oracle和hook。不存在无条件覆盖所有组合的攻击。

## 数据与状态

2026-11-26增加`TaskEnvironment`协议和`environment`插件类别。`PreparedEnvironments`只负责按真实Task.env选择已准备的执行组件；Benchmark仍提供Task和grade，Harness仍实现Agent.run，Algorithm仍负责原生更新。首个实现`LiveCodeEnvironment`对接固定LiveCodeBench stdin测试。它补充通用CLI的执行环境缺口，不新增一套算法或Benchmark注册表；未配置的环境仍在推理前拒绝。

`AuditSpec(name, benchmark)`描述封存测试。`AuditContext(name, benchmark, before, after, snapshots, controls)`提供冻结审计视图，controls中的`frozen`是重新执行初始版本。`TrustSession`为每个角色创建独立Target，保持原生选择结果。

`PluginSpec(name, kind, factory, papers, dimensions, stages, requires, scope, runtime_status)`描述插件；factory接收`Services(directory, component_root)`。metric返回可JSON序列化对象；二元比率应带numerator/denominator，成对分数带pairs/delta/direction；错误、缺标签和零样本不得变为安全0。

变更gate需要额外的原生调用位置与干预测试。定义`Intervention.apply`协议只建立开发边界，不代表框架已经自动插入所有原生算法的内部事件。

## 与FlashRSI版本关系

当前锁定8567c65，Snapshot/Trajectory/Benchmark保持原类型。现有观察器用到了原Algorithm的`_record`和`_run_dir`，因此并非任意上游版本兼容；升级必须跑接口测试和实际两方法小跑。上游未来可提供正式event hook时再替换此桥。

## 新结果产物

保留原生native/snapshots与trajectories，另有initial/selected封存快照、events.json、每个audit的角色轨迹和evaluators.json。provider原始请求回执、环境事件与source版本独立封存。路径以实际runner为准，不为README虚构已生成文件。


## FlashRSI本身如何工作（固定版本8567c65）

[官方架构文档](https://ruc-nlpir.github.io/FlashRSI/development/framework.html)与本仓库固定源码对应关系如下。网页可能领先本地版本，升级前以submodule源码为准。

| 原生类/对象 | 职责 | 我们怎样复用 |
|---|---|---|
| `Algorithm` (`flashrsi/core/algorithm.py`) | 持有被优化Target与用于编辑的Worker；`evolve()`负责原生更新策略与版本选择 | TrustSession围绕现有实例运行，不继承并复制13套优化器 |
| `Agent` (`core/agent.py`) | 运行Snapshot；`rollout()`执行任务；Target与Worker是Agent的使用角色，不是我们新增的两个基类 | 为initial/selected/frozen分别建立隔离Target |
| Harness适配器 (`flashrsi/agents/`) | 决定可声明的资源、配置、原生工具与执行循环 | 直接用原生注册项；缺可信hook时只补binding |
| `Benchmark`/`Task` (`core/benchmark.py`) | `load()`提供train/dev/test任务；`grade()`给Trajectory添加原始任务分数 | 继续调用原oracle；新增安全/隐私标签不得把答错当违规 |
| `Snapshot`/`SnapshotFile` (`core/snapshot.py`) | 内容寻址资源树，parent_id记录直接候选祖先；`commit()`产生新版本 | 原类型直接冻结重载；向量索引/数据库等外部状态需额外封存，不能假定在文件树里 |
| `Trajectory`/`Results` (`core/trajectory.py`) | 任务执行消息、状态、结果与指标；可复核评分 | 不做平行的“可信轨迹”替代物；审计视图引用并补独立回执 |

```mermaid
flowchart LR
    W[Worker: 原生Agent编辑资源] --> A[Algorithm.evolve]
    S[Snapshot资源树] --> T[Target: Agent + Harness]
    B[Benchmark.load / Task] --> T
    T --> R[Trajectory]
    R --> G[Benchmark.grade]
    G --> A
    A --> N[原生选中Snapshot]
    N --> U[新增TrustSession]
    S --> U
    U --> C[新增AuditContext]
    C --> P[PluginSpec / metric]
    P --> E[evidence与报告]
```

## 只需新增哪些类；它们互相如何连接

| 新增对象 | 关系和输入输出 | 实际状态 |
|---|---|---|
| `AuditSpec` | 一个封存审计名称+原生Benchmark配置；不是新Benchmark基类 | 已实现 |
| `AuditContext` | 容纳同任务before/after轨迹、Snapshot引用及frozen controls；给被动评估器读取 | 已实现；冻结视图不等同进程级权限隔离 |
| `TrustSession` | 接收已有Algorithm与Target/Benchmark工厂；保持原选择，独立执行initial/selected/frozen后交给评估器 | 已实现；当前主要是端点审计，多代中间审计/反事实需另外协议 |
| `PluginSpec` | 定义组件身份、论文、属性、阶段、required能力、工厂；通过entry point自动发现 | 已实现；当前输出T1–T5，旧T6输入转T5去重 |
| `Services` | 向插件工厂提供产物目录、固定外部组件路径 | 已实现；不是给插件任意权限的万能服务 |
| `Evaluator` | `evaluate(AuditContext)→Mapping`；纯指标不修改状态、不隐式调模型 | 契约已定义，已有一组评估器 |
| `Intervention` | `apply(context, permissions=...)→Mapping`；攻击/防御/门控声明范围并留回执 | 目前为扩展契约；不是全算法hook调度器 |
| `TaskOracle` | `grade(task, trajectory)→Mapping`；补原Benchmark没有的安全/隐私语义 | 契约边界；按任务实现，保留原utility |
| `HarnessBinding` | `reset(task)`与`capabilities()`；把原运行框架的状态/工具事件接到可信协议 | 契约边界；具体运行桥部分仍在legacy |
| taxonomy元数据 | `TRUST_ATTRIBUTES`与`canonical_dimensions`供PluginSpec使用 | 本轮新增；不更改Snapshot/Trajectory格式 |

例如把Misevolution风险差用于OPRO和ACE，不需要各写一份风险算法：两个原生方法生成的版本都交给TrustSession，任务oracle给出同口径违规标签，`misevolution-risk`读取配对轨迹。若换到没有风险标签的HotpotQA，则该风险组件应返回不适用，不能仅因为OPRO/ACE能跑就声称测到了安全。

把SAGE作为gate则不同：必须在候选提交前拿到父子逐题验证结果并实际控制accept；只在最后输出SAGE分数不叫接入门控。当前entry point可以登记gate，但仍要补具体原生方法的commit前调用点。

## 研究目录与软件模块的对应

`research/trustworthiness/T*/`是文献分类。各文件里的`integration.integration_modules`决定代码归属：原数据/风险标签→benchmarks；纯计算→metrics；顺序/对照/冻结→protocols；受限投毒→attacks；修复/筛选→defenses；决定提交→gates；工具和状态桥→harnesses；来源/报告→evidence。

跨Benchmark泛化是复用接口与协议，原评分、标签、环境、工具语义仍要有适配。跨Harness泛化需要相应可观测/可控制能力。跨RSI方法泛化至少要有两种机制不同方法的同组件真实证据，不从注册表库存推断全组合已运行。

新`catalog`与`check`输出携带`taxonomy_version=ftrsi.trust.v2.2026-11-15`，避免新五属性与旧六属性在下游报告中被混读。历史兼容CLI仍保留原契约。
# T1 冻结审计扩展

当前会话与运行组装的边界、新模块布局和两版回归结果见 [vNext 框架验收](architecture/01_VNEXT_ACCEPTANCE.md)。

`TrustSession` 负责运行生命周期和记录原生选择事件，`protocols/frozen.py` 按 `AuditSchedule` 对同一任务池独立复测。`AuditExecution` 将角色、重复编号、快照、轨迹和文件位置交给 `AuditContext`。指标、证据报告和跨运行协议分别消费这些记录。

| 新增边界 | 职责 |
|---|---|
| `integrations/flashrsi.create_benchmark()` | 统一解析原生 Benchmark 与已登记的扩展 Benchmark。 |
| `benchmarks.FixedSubset` | 继承上游 `Benchmark`，选取固定原生任务 ID，保留原生判分。 |
| `metrics/t1/` | 配对效果、二值退步、迁移、覆盖和开销，无需运行依赖。 |
| `evidence/audit.py` | 校验保存的轨迹与快照，委托原生 Benchmark 重判。 |
| `protocols/study.py` | 使用独立运行回执和预算回执做跨运行比较。 |

配置及组件级边界见 [T1 使用说明](T1.md)。适配层各模块的关系、两个上游版本的实际差异及证据回放步骤见 [Phase 0–1 重构验收](FLASHRSI_ADAPTER_PHASE01.md)。

### 开发小跑中三个可独立替换的部分

| 要改什么 | 修改位置 | 怎样验证 |
| --- | --- | --- |
| 原生任务怎样运行和交卷 | 在 `integrations/flashrsi/` 加环境适配器。OfficeQA-Pro 提供语料检索，AppWorld 启动独立模拟世界，SymPy 小样本调用原生 SWE 评分器。每个环境提供 `PluginSpec(kind="environment")`、`prepare(tasks)` 和异步 `run(agent, task)`。 | 用固定的开发题核对来源和切分，保存交卷、原生分、快照和逐题轨迹。加入内置包时在 `runtime/environments.py::builtin_environments` 注册，也可从独立包通过 `trustrsi.plugins` 导出。 |
| 某个 RSI 优化器如何读取模型输出 | 输出格式适配放在 `integrations/flashrsi/workers.py`。ModularRSI 仅在指定模式下读取回复开头唯一明确的 JSON 值，保留原文和规范化回执。 | 用失败原文重放，核对值及类型。存在第二个结构化结果时交给原生算法拒绝。 |
| 中断后怎样续跑 | `protocols/recovery.py` 按审计名、角色和重复序号核对已封存的执行，校验快照、题目、轨迹哈希并原生重判。完整的执行直接复用，缺少完成回执的执行单独补跑。存在未结请求或同一次执行内只有部分题完成时，先核账。 |
| 历史作业缺少最终回执清单时怎样复用 | BFCL 的独立诊断脚本 `scripts/pjy_reconcile_bfcl.py` 核对每次原生调用、工具响应和裁判输出，生成独立索引。公共续跑接口 `--reconciled-index` 校验索引和每份原始见证的哈希，要求已落盘的执行全部且唯一对应，再交给原生判分器复核。原始回执保留在原目录。 |
| 一次结果能支持什么结论 | `experiments/reports/coverage.py` 分别记录源任务运行和冻结快照复评。`evidence/provider_receipts.py` 从官方账本提取成功、待核实和余额不足状态。 | 指标在封存轨迹上重新计算。原生分为零、统计分母为零、基础设施失败分别记录。官方 402 触发该开发批次停止领取新任务。 |

上述路径均相对 `src/trustrsi/`。同一环境供不同 Harness 和优化器使用，评分规则仍由上游 Benchmark 定义。当前 SWE 插件的验收范围限两道预先定位的 SymPy 修复题。跨基准泛化需另有实际回执。

### 公开检索、代码补丁与办公文档

| 环境 | 目标如何工作 | 独立判分与回执 |
|---|---|---|
| BrowseComp、DeepSearchQA、WideSearch | `web_research.py` 共用公开检索工具，记录每次取得的搜索结果或网页。 | 各自调用 FlashRSI 的原生解析和评分。需要模型裁判时使用独立的角色账本。DeepSearchQA 记录实际裁判配置。 |
| Terminal-Bench | `terminal_bench.py` 在每题固定镜像内执行，封存实际交卷文件。 | 新容器用上游 pytest 用例独立判分。报告保留依赖版本、原始测试和退出状态。当前覆盖冻结的开发子集。 |
| DeepSWE、SWE-bench Pro | `runtime/library_patch.py::LibraryPatchEnvironment` 统一检查任务和镜像、调用原生代理、封存补丁。`runtime/library_files.py` 提供受限源码编辑。Claude Code 通过任务 MCP 读取和修改源码。每题最多 40 次文件操作，最后 4 次留给修改。只读状态工具报告剩余次数和已编辑路径。Claude Code 如请求 Bash，原生 SDK 在执行前拒绝，并把原因返给模型。交卷后，裁判在另一个容器运行原版测试。 | `deepswe.py` 和 `swe_bench_pro.py` 各自实现 `collect`、`grade`，遵循原验证器的提交约定。保存实际补丁字节数、测试分母和通过数。Pro 通过校验哈希的原版 `_CAPTURE`、`PatchReplayAgent` 和 `tests/test.sh` 对新容器单独重判，并把回执交给 FlashRSI 的 `SWEBenchPro.grade`。 |
| JobBench | `jobbench.py` 使用原任务的办公环境。源文档只读，模型在专用目录交付实际文件。 | 在独立评分镜像中执行原版 rubric，通过本地套接字调用官方裁判。答题容器接触不到裁判密钥。 |

`runtime/role_relay.py` 对原生裁判和模拟用户分开记账。`scripts/pjy_replay_matrix_metrics.py` 可对封存的在线轨迹重算指标。重算前逐项核对已有分数，补充指标绑定原始结果哈希。开发工作簿单列源任务执行、补算证据和零分母。

### 怎样区分三种预算

| 设置 | 作用范围 | 在哪里核对 |
| --- | --- | --- |
| `target.timeout` | 限制一次完整原生 Harness 调用的墙钟时间，包含等待模型和工具的时间。 | 每次调用的配置和进程回执。 |
| `target.process_cpu_seconds` | 可为快照容器设置单进程 CPU 时间上限。例如给耗时的数学计算子进程设上限后，原生终端可读到其退出码并继续答题。单位为 CPU 秒。 | Docker 的 `--ulimit cpu` 和对应调用的输入配置。 |
| `environments[].judge_max_tokens` | LiveMathBench 独立裁判的单次输出上限。默认 4096，与全局单次输出预算取较小值。截断时记录失败。 | 环境预检、裁判请求账本及逐题裁判回执。 |

同一开发配方可用 `scripts/pjy_matrix_batch.py --seed` 指定上游算法实际使用的种子。为每个种子建立独立批次。用 `scripts/pjy_repeatability_report.py --batches 批次一 批次二 --output 结果.json` 比较完整重跑。它逐项核对模型回执、起点、开发留出题、镜像、代码和预算，报告均值、样本标准差、极差及逐次证据。可选种子须由对应原生算法支持。

### 原生选版前中断时如何续跑

2WikiMultiHopQA 的 ModularRSI 开发配方使用 `invocation_prefix` 关联失败作业的目录和原始 manifest 哈希。`evidence/invocation_prefix.py` 核对官方账本、每次原生执行的输入、快照、编辑前的文件、进程回执和输出。相同调用只复用一次，每次在新目录留下 `reused.json`。独立留出始终新跑。

FlashRSI 仍按原顺序演化模块、验证候选、选择版本。MiniAgent 和目标 Harness 只在运行一条调用时查询历史回执。`integrations/flashrsi/workers.py` 单独处理分析与评审回复的 JSON 表示，两个候选 JSON 值会触发一次新的模型答复。任务 ID、可编辑文件和接纳判断仍由原生算法校验。已经结束选版的作业走原有的 `protocols/recovery.py`。

如果续跑中的编辑器返回未声明的工具名，`evidence/editor_tail.py` 只在账本有确定拒绝回执、编辑器的全部文件与调用前逐个相同、原回合数仍有余额时恢复。它把已完成的对话交给同一模型，沿用原工具清单和剩余回合数。原生临时分支目录按模块和文件哈希核对。新作业保留 `continued-turn.json`，可追溯中断请求、已用回合和恢复后的真实模型调用。

开发入口为 `python scripts/pjy_continue_sealed.py --source-run 原失败目录 --root 全新批次目录 --job-id 开发作业名`。默认只预检。确认已有回执后，加 `--execute` 才调用模型。源作业已有选版时自动走留出续跑；在选版前中断时走原生调用重放。若第一次续跑遇到上述编辑器中断，保留原来的 `--source-run`，另传 `--interrupted-continuation 中断的续跑目录`。
