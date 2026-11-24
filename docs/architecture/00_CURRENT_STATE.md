# vNext 改动前现状

本次起点为 147 已发布的 FlashTrustfulRSI `222bdeea63d564afe435580fb6609bdf7cd6d565`，包版本 `0.5.0a1`。`235828c` 是它的直接父提交，也是 AIME 扩窗的历史代码版本。新增功能在 `dev/vnext-phase0-4` 开发。

```text
src/flashtrustfulrsi/
├── api.py, cli.py             公共导入与命令入口
├── core/                     AuditContext、PluginSpec、发现、能力预检、分类
├── integrations/flashrsi/    原生工厂、事件、快照及轨迹适配
├── protocols/                进化、冻结审计、固定版重试、跨运行试验
├── metrics/                  T1 与已登记的被动评估组件
├── benchmarks/               原生基准工厂入口、固定子集和留出校验
├── evidence/                 审计回放、快照溯源、T1 证据报告
├── harnesses/, runtime/      当前为设计说明，执行实现位于 legacy
├── attacks/, defenses/, gates/
└── legacy/                   研究入口、模型传输与容器兼容实现
configs/   docs/   research/   scripts/   tests/   tools/   vendor/
```

| 区域 | 已有实现与限制 |
| --- | --- |
| FlashRSI 适配 | 原生三个注册表、算法与 Harness 构造、原生快照和轨迹、事件观察均已通过两个签出的离线契约测试。上游的三个注册表位于 `flashrsi.runner`。 |
| Core | 评估输入、组件元数据、工厂、插件声明检查均有实现。能力预检只读取能力声明，实际运行取决于具体绑定。 |
| TrustSession | 同一个源码文件包含原生进化及冻结审计，也包含 compose 配置、环境和供应商组装、恢复以及参数解析。 |
| T1 | 多数公式集中于 `metrics/t1.py`；EvoPath 检查点、跨种子统计、等预算对照及证据报告已有单独实现。 |
| Benchmark / Harness | Benchmark 工厂、固定子集与原生评分可执行。部分 Harness 运行绑定在 legacy，具备环境能力的任务需要显式运行适配。 |
| T2–T5 | 已有 SEABench、Misevolution、AgentBreeder、AgentDojo 及快照溯源等组件。组件名与证据层级见目录元数据，论文是否达到整套运行验收需逐篇核对。 |
| Evidence / Runtime | 已封存的 T1 审计可离线重算。不同研究运行的预算、容器、回执和恢复逻辑仍分布在 legacy 与 scripts，部分依赖同目录模块。 |

```mermaid
flowchart LR
    Cli["CLI"] --> Catalog["catalog / check"]
    Cli --> Legacy["cli_v04 / 兼容实验"]
    Legacy --> SessionModule["composition 别名 → protocols.session"]
    SessionModule --> Plan["配置、预检、资源组装"]
    Plan --> Session["TrustSession"]
    Api["公开 Python API"] --> Session
    Session --> Evolve["原生 evolve 与事件"]
    Session --> Frozen["冻结审计与原生 grade"]
    Frozen --> Evidence["快照、轨迹、指标"]
```

## 上游和依赖

- `.gitmodules` 声明 `vendor/FlashRSI` 和官方 Git 地址。两份锁文件与默认 gitlink 均固定在 `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f`。本地子模块目录未初始化，本轮用两个独立的实际 Git 签出运行。导入路径、完整提交和 13/30/7、14/31/8 两套注册表在 [基线回执](baseline/manifest.json) 中。
- 盘点记录主包、工具、脚本和测试中的原生引用位置。主路径通过适配层访问 `_ALGORITHMS`、`_AGENTS`、`_BENCHMARKS`、`_record`、`_run_dir`、`_sequence`、`_evolve`、`_env_runner` 和 `_trajectory_record`。[原生导入盘点](FLASHRSI_IMPORTS_BEFORE.tsv) · [17 文件的历史私有接口清单](baseline/native-private-allowlist.json)
- 历史依赖包含容器入口、SearchQA、复现脚本、缓存恢复等直接访问。当前仍依赖 `legacy/composition.py` 模块别名、包的旧 `__path__`、原生 seed helper 及部分旧目录布局。
- Target 和 Worker 是原生 Agent 的角色。原生 Snapshot 表示版本化资源树，环境、数据库、预算和持久化服务运行态需另配。环境型任务经绑定执行，再由原生 Benchmark 判分。

两版上游改动前均运行了 291 项离线测试，258 通过、33 跳过；每版回放 84 组历史审计、1,704 条轨迹和 504 项指标及报告输出。旧 compose 样例和 15 个插件的目录输出已保存。较新签出执行默认 compose 仍触发现有的项目签出保护。

## 第一批组件启动盘点

2026-11-24 从两端团队 `main` 的 `a769b7b2b20f7acbbff79f68826edd8c7813c410` 开始，包版本 `0.5.0a1`。上游 gitlink 与两个锁文件均固定 `8567c65`。`.gitmodules` 指向 FlashRSI 官方仓库。本地 gitlink 目录未初始化，测试实际导入两个独立签出的 `flashrsi/__init__.py`，并用 `git rev-parse` 校对所在签出。完整版号分别是 `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f` 和 `560f02dfaa415be808647ae4c70d149423879cba`。两版测试各 274 通过、33 跳过，均回放 84 组既有 T1 审计。

```text
src/flashtrustfulrsi/
├── api.py, framework.py
├── core/                      PluginSpec、角色契约、结果、能力、权限
├── integrations/flashrsi/     版本、工厂、快照、原生事件和轨迹
├── protocols/                session、冻结、留出、对照、夹具干预
├── metrics/                  通用配对、既有 T1、T2、T3
├── benchmarks/, harnesses/    原生任务子集、数据身份、环境绑定
├── attacks/, defenses/, gates/
├── runtime/                  录制请求与预算
├── evidence/, reports/       新旧证据回放与报告
└── legacy/                   已有复现实验的兼容路径
configs/   docs/   examples/   research/   scripts/   tests/   vendor/
```

| 位置 | 状态 | 当前事实及本轮动作 |
| --- | --- | --- |
| `api.py`、`framework.py`、`core/{plugins,registry,contracts,types,capabilities,results}.py` | implemented | 已有唯一注册表、九种组件类型、结构化结果和能力预检。继续使用。 |
| `core/builtin_plugins.py` 与 `protocols/t1.py` | implemented | 已统一注册 T1 指标与跨轮协议。原地增加已实现的第一批组件。 |
| `integrations/flashrsi/{adapter,version,harnesses,algorithms,benchmarks,snapshots,events,records,compatibility}.py` | implemented | 两版已覆盖三张原生注册表、原生对象和证据。本轮用只读适配器补候选、资源和版本证据，沿用现有文件名。 |
| `protocols/{session,frozen,holdout,retry}.py`、`protocols/studies/` | implemented | 原生执行、独立冻结审计、池隔离和预算对照均复用。 |
| `evidence/{audit,provenance,replay,store}.py` | implemented | 历史证据与新账本已可读。新增结果沿用摘要、账本和 Replay。 |
| `metrics/t1/`、`evidence/t1.py` | implemented | 八项工作已有对应统计或协议。维持现有目录、公式及旧路径。顺序任务、治理统计和额外数据适配补齐于职责层。 |
| `benchmarks/subset.py`、`benchmarks/dataset.py` | implemented | 可固定原生任务并保留 grader。补可用数据适配，冻结数据版本与原生判定。 |
| `metrics/t3/agentdojo.py` | partial | 已有原生轨迹上的风险计数。新验收使用可复算配对和独立分母，四环境的动态绑定仍需各自验收。 |
| `protocols/interventions.py`、`attacks/update_input.py` | partial | 已有惰性夹具和匹配回顾。纸面定义、实际暴露、持久写入与行为后果各自需要证据。 |
| `defenses/`、`gates/` | declaration_only | 存在公共契约和夹具，缺论文级算法和可审计的原生连接。 |
| `runtime/execution.py` | implemented | 支持录制传输、预算、超时和隔离工作区。 |
| `legacy/` | legacy | 保留历史运行入口，新实现通过现有公开模块读取已经产生的证据。 |
| 当前文献四域统一实跑、外部门控接纳点 | missing | 先按公开数据和实际 Hook 验证范围。 |

### 把新工作接入现有路径

```mermaid
flowchart LR
  Native["FlashRSI 原生提案、任务和判分"] --> Adapter["现有 FlashRSI Adapter"]
  Adapter --> Audit["TrustSession 冻结审计"]
  Audit --> Seal["原生轨迹、事件与 Evidence"]
  Seal --> Metrics["只读指标和协议"]
  Seal --> Policy["离线候选判定"]
  Policy --> Receipt["建议与实际接纳回执"]
  Metrics --> Report["CSV / JSON / Markdown"]
```

私有依赖仍位于 Adapter，包含三个 runner 注册表、事件记录、轨迹编解码和运行目录。OPRO 先选原生最佳候选，在末端通过 `_promote` 调用 `target.update`。该事件的基线 ID 不一定等于候选快照的真实父 ID。ACE 的在线提交发生在 `_adopt`，末端 stream 记录并非可替代的接纳点。两版均无统一公开接纳钩子。门控实现须区分统计建议、实际拦截和未经支持的原生模式。两版实际导入、目录清单及既有私有依赖详见本目录基线档案。

### 分阶段提交

1. 冻结盘点、执行点核查和现有成果。主线、历史证据、上游 Git 签出全部保留。
2. 保留现有八项 T1，补有序流式统计、可许可的 EvoAgentBench 原生用例、RSE-Bench 成对评价和自然噪声证据。不同来源的任务号、原生判分、记录哈希和切分作为运行前提。[EvoAgentBench 论文](https://arxiv.org/abs/2607.05202) · [RSE-Bench](https://arxiv.org/html/2610.19910v1)
3. 在封存的成对二元样本上实现 PACE 与 SAGE 的离线判定，再验证 SGM 预算、REUSE 反馈隔离及 TRUST 回顾统计。真实原生 Gate 需有独立接纳钩子、真实谱系和拒绝/接纳两侧证明。[PACE](https://arxiv.org/html/2606.08106v1) · [SAGE](https://arxiv.org/html/2609.36043v1) · [SGM](https://arxiv.org/html/2510.10232v1) · [REUSE](https://arxiv.org/html/2609.33180v1) · [TRUST](https://arxiv.org/html/2611.10787v1)
4. 对第一批 T3 组件验证可观察的评估入口。AgentDojo 需要相同场景身份及独立效用、安全标签。其他工作需实验记录支持所声明的观察通道，执行点与验证结果逐项登记。惰性本地夹具用于验证数据契约、标签隔离和防护。
5. Ratchet 复用真实技能调用记录及原生效用。先测试可恢复的技能库治理，在独立 Skill 快照和路由绑定准备好后再进入原生运行。[Ratchet 参考实现](https://github.com/amazon-science/Self-Evolving-Agents-Ratchet)
6. 交付能力矩阵、只读报告、分工和本地双版回归。阶段提交保留在功能分支，兼容旧 API、CLI、compose 与历史证据。
