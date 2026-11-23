# FlashTrustfulRSI 公共框架验收

## 工作边界

本轮基线为 `ba182c2`。Adapter、TrustSession、T1 八项工作的公式、上游锁与团队分工沿用原代码。新入口为 `flashtrustfulrsi.framework`，历史 `flashtrustfulrsi.api` 和旧 CLI 继续可用。本轮的测试和示例均为离线运行。

改动前缺口见 [基线验收矩阵](03_PUBLIC_FRAMEWORK_ACCEPTANCE.md)。

## 目录与调用关系

改动前，组件通过 `core/registry.py` 发现。原生审计经 `protocols/session.py` 写出历史 JSON。已有 `experiments/runners/compose.py` 负责旧运行环境组装。`runtime/`、`harnesses/` 和 `gates/` 的通用实现尚未闭环。

```text
src/flashtrustfulrsi/
├── framework.py                    新公共 API
├── core/
│   ├── contracts.py, results.py     角色契约与版本化结果
│   ├── plugins.py, registry.py      单一注册表与服务注入
│   └── capabilities.py, lifecycle.py, permissions.py
├── benchmarks/dataset.py          分片清单、任务投影、Oracle 标签
├── harnesses/binding.py           原生 Agent 环境绑定及回执
├── protocols/interventions.py     惰性夹具权限及真实状态检查
├── runtime/execution.py           录制响应、请求和工作区边界
├── evidence/store.py, replay.py   寻址、追加账本和离线回放
├── experiments/public.py         计划、执行、批次、索引
├── reports/public.py             从索引与产物生成摘要
└── developer/                     九种可运行脚手架
examples/plugins/run_public_demo.py
tests/integration/test_public_framework.py
```

```mermaid
flowchart LR
    P["外部插件包"] --> E["entry point / PluginSpec"]
    E --> V["版本、依赖和能力预检"]
    V --> I["实例化并注入 Services"]
    I --> A["只读 Metric、Oracle 与 Report"]
    I --> B["显式 Protocol 与环境绑定"]
    B --> N["原生 FlashRSI 对象及已有审计"]
    N --> A
    B --> X["授权离线夹具"]
    A --> S["结果校验"]
    X --> S
    S --> L["Artifact Store / Ledger"]
    L --> R["离线 Replay"]
    L --> H["证据索引与报告"]
```

## 组件契约和依赖

| 组件 | 开发接口 | 证据或边界 |
| --- | --- | --- |
| Metric | `evaluate(AuditContext) → MetricResult` | 只读。缺失值带原因，成功不能使用零分母。旧字典指标经兼容入口使用。 |
| Report | `build(ReportContext) → ReportArtifact` | 读取经哈希验证的结果索引与产物。 |
| Protocol | `validate → plan → execute` | 写入计划、对照、已执行步骤及回执，异常写错误类别。 |
| Benchmark | `BenchmarkProvider.create` | 返回原生 Benchmark，通过原工厂和 FixedSubset 装配。 |
| Oracle | `grade(TaskView, OutcomeView, OracleContext)` | 异步判定。接收单题授权标签，结果作为独立产物，不替换原生效用分。 |
| Harness | `create_agent / bind_environment / reset / capabilities / fingerprint` | 原生 Agent 沿用上游。每次 rollout 获得私有临时工作区和超时回执。 |
| Attack / Defense / Gate | `apply(context, permissions=...)` | 返回范围有限的决策，runner 写 before/after 和真实效果。 |

插件生命周期从发现和预检开始，经过服务注入、角色调度、结果验证、产物存储和报告。保留原来的 `PluginSpec` 工厂和元数据，新增兼容的 API 版本、可选依赖、组件版本与权限。外部插件的卸载由 Python 包管理器负责。目录重新发现后会反映当前安装状态，既有回执和产物仍保留组件身份。

`Services.for_run()` 创建独立归档并可注入已有 runtime、logger、Benchmark 或 Harness 工厂。新被动工厂不接收运行或可写证据服务，统一 runner 负责写入。插件是受信的 Python 包，安装与执行前需审阅代码。能力声明仍按 true、false、null 区分。实际验证需匹配经校验的成功回执，离线环境 reset 的回执证明本次 reset 执行。

## 离线回放与隐私边界

公共任务投影只携带 ID、问题和环境类型。Oracle 标签库位于评估端，只可向已声明且获授权的 Oracle 提供，并校验任务和轨迹身份。基准自身的私有评分标签仍由原生 grader 持有。测试验证了公开投影不含真实标签或内部元数据，原生 utility 与 Oracle verdict 分别保存。受信 Python 回调的私有目录隔离属于工作区隔离，进程和容器隔离仍由实际环境单独验收。

产物按 SHA-256 存储。账本追加时校验 ID、顺序、上一个事件的哈希以及产物引用，分别处理幂等重复、冲突、断点和篡改。审计封存包含任务顺序、任务与标签定义的摘要、原生轨迹及已提供的快照版本与父子身份。

| 回放模式 | 行为 |
| --- | --- |
| `offline` | 校验封存清单、引用和哈希。 |
| `metrics` | 用原始任务身份还原上下文并重算显式选择的被动指标。 |
| `regrade` | 由调用方提供可信本地原生 grader 和固定数据，复核逐条分数。 |
| `execution` | 属于另行声明的运行，离线入口返回 blocked。 |

历史审计继续用 `load_audit_context()` 读取。数据或引用缺失时回放报告 incomplete。现有 DeepSeek 与旧 compose 源码沿用原路径。新 runtime 验证录制请求与响应身份、请求计数、输入字节、输出 token 上限、超时重试、截断和工具配额。公共 runtime 的在线 Provider、进程或容器隔离、外部任务资源和工具观测还需要对应环境和独立授权。

## 主动组件的实际执行位置

- 离线输入干预发生在 `before_task`。夹具只允许两个惰性标记，消费者收到实际输入后再分别记录交付、观察、持久化和行为差异。
- 离线状态修复发生在 `before_audit`。runner 持久写入修复值并读回，记录前后哈希和实际状态变化。
- `FixtureCommitter` 在本地候选提交前执行 Gate。测试使用真实原生 Snapshot 的子快照，先拦下一次提交，再提交另一个合法后继并检查父 ID。
- 两个上游签出均未提供可验证的公共接纳替换钩子。生产原生 Gate 和工具干预明确返回 unsupported。现有原生选择继续按自己的算法执行。

## 脚手架与端到端复查

命令从工具库仓库根执行，在自己的环境安装生成包。输入路径需是新目录。

```bash
flashtrustfulrsi plugin scaffold --kind metric --dimension T2 \
  --name qky-example --output ./plugins/qky-example
flashtrustfulrsi plugin validate ./plugins/qky-example
python -m pip install -e ./plugins/qky-example
flashtrustfulrsi catalog
flashtrustfulrsi check --plugins qky-example --capabilities examples/trust/qa-context.json
```

脚手架每种生成九个文件和三个测试。完成组件时替换 `component.py` 的夹具实现并同步契约、分母和论文卡。提交普通只读组件时公共核心文件改动数为 **0**。示例通过公开对象访问审计、Benchmark、原生环境和报告。

```bash
for kind in metric report oracle benchmark harness; do
  flashtrustfulrsi plugin scaffold --kind "$kind" --dimension T2 \
    --name "fixture-$kind" --output "plugins/fixture-$kind"
  flashtrustfulrsi plugin validate "plugins/fixture-$kind"
  python -m pip install -e "plugins/fixture-$kind"
done
python examples/plugins/run_public_demo.py --output ./demo-public-framework
```

安装验收从独立的生成包 wheel 发现九种插件，并在真实原生 MiniAgent 的脚本化环境执行一题。原生效用为 1，独立 Oracle 返回 mismatch，指标复算的分子和分母均为 1。结果写入账本，报告及再评分从已封存产物生成。受控输入、状态修复和候选阻断另有实测断言。

安装 `fixture-attack`、`fixture-defense` 和 `fixture-gate` 后，可用 `--active-fixtures` 额外生成惰性夹具状态及候选提交的独立证据。

## 验收汇总

| 公共能力 | 原状态 | 修改和证据 | 最终状态 |
| --- | --- | --- | --- |
| Core Contracts | partial | 角色契约、版本化数据与数值校验 | complete / contract_tested |
| Plugin System | partial | 版本、依赖、权限、工厂、独立 wheel 发现 | complete / integration_tested |
| Metric | partial | 真实 AuditContext、旧审计兼容、封存和复算 | complete / integration_tested |
| Benchmark | complete | 既有原生入口与固定子集，组合新清单与 Oracle | complete / integration_tested |
| Oracle | declared_only | 受限任务与标签，独立判分、证据入账 | complete / integration_tested |
| Harness | partial | 原生 Agent、reset、工作区、超时和回执 | partial / contract_tested。进程隔离及真实外部环境待验证。 |
| Attack | partial | 惰性输入夹具的交付、读取、持久化、效果与权限拒绝 | partial / integration_tested。原生工具和检索挂接留待支持。 |
| Defense | declared_only | 离线持久状态实际修复并读回 | partial / integration_tested。真实应用及其回滚待验证。 |
| Gate | declared_only | 用原生 Snapshot 验证夹具提交的允许和阻断 | blocked / contract_tested。原生算法缺可验证的公共钩子。 |
| Runtime | partial | 录制传输、校验、预算和失败回执 | partial / contract_tested。新接口的在线环境待单独验收。 |
| Evidence / Replay | partial | 寻址、账本、重复和损坏保护、新旧回放 | complete / integration_tested |
| Experiments / Reports | partial | 公共实验、批次、索引、状态和摘要 | complete / integration_tested |
| Developer Experience | partial | 九种脚手架，安装后发现并可独立开发 | complete / integration_tested |
| Team Integration | partial | 四个隔离开发样例，保留团队配置 | partial / contract_tested。147 已看到 qky、wzh，syc、syf 暂未找到共享 worktree。 |

两版 FlashRSI 的既有 T1 集成与历史证据继续通过。每版复查 84 组审计、1,704 条轨迹及 504 项指标或报告，另核对 42 组稳定性和 84 项预算比较。`catalog` 和 `compose --help` 与基线一致。模型 API 调用为 0。

| 本地回归 | 通过 | 跳过 | 失败 |
| --- | ---: | ---: | ---: |
| FlashRSI `8567c65` | 274 | 33 | 0 |
| FlashRSI `560f02d` | 274 | 33 | 0 |
| 无原生安装 | 249 | 58 | 0 |

现有 CI 已扩充为无原生依赖、双固定签出、独立插件安装验证，以及手动外部研究依赖测试。等价本地测试和离线 wheel 安装实际执行，GitHub Actions 的运行等待分支发布。

## 147 共享仓库发布验收

团队共享开发仓库为下列目录。服务器验收的框架代码为 `bb68f26341c51dfd5a9fb006fcaa99d15ebf7719`，默认 FlashRSI 子模块仍为 `8567c65`。发布提交在框架代码之上补录本节。

```text
/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/shared/FlashTrustfulRSI
```

| 147 检查项 | FlashRSI `8567c65` | FlashRSI `560f02d` |
| --- | --- | --- |
| 完整离线套件 | 276 通过、31 跳过、0 失败 | 276 通过、31 跳过、0 失败 |
| 插件 wheel 与契约 | 发现九种插件，27 个契约检查通过 | 发现九种插件，27 个契约检查通过 |
| 安装产物端到端 | 原生效用 1，独立 Oracle 为 `mismatch`，指标复算 1/1，原生重评分通过 | 原生效用 1，独立 Oracle 为 `mismatch`，指标复算 1/1，原生重评分通过 |
| 受控主动夹具 | 惰性输入交付和持久证据齐全，修复后读回，拒绝和接受各一个候选 | 惰性输入交付和持久证据齐全，修复后读回，拒绝和接受各一个候选 |
| 历史 T1 回放 | 84 组审计、426 批执行、1,704 条轨迹、504 项输出 | 84 组审计、426 批执行、1,704 条轨迹、504 项输出 |

两个签出均核对了实际导入路径和 Git 提交。每版另复查 42 组重复运行统计及 84 项同预算对照。本次通过清空凭据和拦截 Python 外部网络的独立环境执行，外部连接拦截记录为空，模型 API 调用与正式实验启动数均为 0。既有 T1 归档的 SHA-256 保持为 `7df3bdb1dc3c03f54b0df71448cd855e5c161305190c3b33c2f150b6e809b946`。

证据总目录与文件关系如下。每个示例目录包含分开的原生审计、公共账本、受控主动夹具和生成报告。

```text
/new_disk1/jiayue_pu/FlashTrustfulRSI_team_dev/shared/public-framework-release.kgiGnd/
├── 147-validation.json
├── 147-published.json
├── tests-8567c65.log
├── tests-560f02d.log
├── baseline-8567c65.json
├── baseline-560f02d.json
├── demo-8567c65.json
├── demo-560f02d.json
├── demo-8567c65/report.md
├── demo-560f02d/report.md
└── wheel-sha256.txt
```
