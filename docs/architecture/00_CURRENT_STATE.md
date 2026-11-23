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
