# TrustRSI 架构与第一批组件

FlashRSI 运行 Agent、生成候选、执行任务、选版本并给原生任务判分。TrustRSI 接收这些原生对象，组织独立测试、保存证据，也允许实验者在核实的接纳或治理位置启用额外组件。默认 `compose` 沿用原生选择规则。

```mermaid
flowchart LR
    Plan["方法 × Benchmark × Harness + 可信组件"] --> Core["PluginSpec / Services / 能力预检"]
    Plan --> Adapter["FlashRSI Adapter"]
    Adapter --> Native["FlashRSI: Algorithm、Agent、Benchmark"]
    Native --> Pick["原生候选与最终选择"]
    Pick -. "只在授权的 OPRO 单步模式" .-> Gate["独立接纳集 → PACE / SAGE"]
    Gate -. "决定及实际快照回执" .-> Pick
    Pick --> Session["TrustSession: 初始、选中、独立无更新"]
    Session --> Context["AuditContext: 原生轨迹、评分、快照"]
    Core --> Context
    Context --> Metrics["只读指标、对照汇总、可信标签"]
    Context --> Store["Evidence: 工件、账本、回放"]
    Metrics --> Report["JSON / CSV / Markdown"]
    Store --> Report
```

## 代码怎么分

| 位置 | 负责什么 | 先看哪个入口 |
| --- | --- | --- |
| `core/` | 已有的组件身份、能力、权限、类型 | `core/plugins.py` 的 `PluginSpec`、`Services`；`core/registry.py` 的 `create_plugin`、`preflight` |
| `integrations/flashrsi/` | 唯一的原生版本和注册适配，原生事件和轨迹编解码 | `adapter.py` 的 `FlashRSIAdapter`；`commit.py` 的单步 OPRO 接纳入口 |
| `protocols/` | 何时运行，按什么数据和对照运行 | `session.py` 的 `TrustSession`，`frozen.py`、`holdout.py`，`studies/noise.py` |
| `benchmarks/` | 对齐原生任务 ID、选择分片、附加独立判定 | `dataset.py` 的 `PreparedDataset`；`subset.py` 的 `FixedSubset`；`evoagentbench.py` 的软件和数学取样 |
| `harnesses/`、`runtime/` | 环境绑定、重置、录制传输和预算 | `harnesses/binding.py`；`runtime/execution.py` |
| `metrics/` | 读冻结记录并计算 | `metrics/t1/sequential.py` 的 `SequentialAudit`；`metrics/t3/agentdojo.py` 的 `AgentDojoPairedAudit` |
| `gates/`、`defenses/` | 接纳判定、治理可见状态 | `gates/statistical.py` 的 `Pace`、`Sage`；`gates/studies.py`；`defenses/skill_lifecycle.py` |
| `evidence/`、`reports/` | 保留原始证据及展示 | `evidence/store.py` 的 `ArtifactStore`、`EvidenceLedger`；`evidence/replay.py`；`reports/tabular.py` |
| `experiments/`、`legacy/` | 实验组装与历史兼容 | `experiments/public.py` 的公开运行契约；`legacy/` 的既有复现入口 |

T1–T5 是标签，组件优先按职责归档。外部插件用 `trustrsi.plugins` entry point。仓库内置插件加入现有发现入口，T1 内置项由 `protocols/t1.py` 汇入 `core/builtin_plugins.py`。原生算法仍用 FlashRSI 自己的注册表。团队发行包的导入根为 `trustrsi`。原生 Benchmark 与 BenchmarkProvider 工厂在 `BenchmarkAdapter.create` 汇合。历史实验角色及只读记录另见 [逐项核验](../team/WORKSHEET_AUDIT.md)。

## 实际的五个边界

1. **运行边界**。进化只接触优化任务。冻结审计在新绑定上独立运行版本，原生 `Benchmark.grade()` 继续负责效用。不同运行的任务切分和版本单独保存。
2. **任务边界**。先确定 split、ID、顺序和数据哈希。每个 EvoAgentBench 插件提供一份单角色原生数据视图。软件侧把选中的官方 SWE-bench 行映射到原生切分。额外可信标签另有来源和口径。
3. **统计边界**。指标读取轨迹，协议决定如何得到可比较的轨迹。顺序统计按预定任务前缀输出原生分数与每题资源。T3 的安全判定来自独立标签。缺失标签保留为空值并给出分母和原因。
4. **接纳边界**。OPRO 在单步结束后通过原生 `_promote` 选择版本。显式适配器保留原生提案、打分和排名，在这一个位置核对预声明的独立任务、候选身份和证据工件。接纳或保留原快照后再记录有效版本。ACE 的在线接纳点是 `_adopt`，沿用原生流程。其他算法仍需各自核实。
5. **证据边界**。原生 `Snapshot` 保存已声明资源，外部容器、数据库和技能索引需要独立绑定或重置。门控把检查集清单、评分记录、建议和有效快照分别封存。历史证据只读回放。文件的 SHA-256 证明字节一致，独立标签由实验者提供并验证来源。

## 最短用法

```bash
python -m trustrsi catalog
python -m trustrsi check --plugins t1-ordered-audit --capabilities examples/trust/qa-context.json
python examples/trust/run_first_paper_batch_offline.py /tmp/ftrsi-first-batch
```

示例会创建新的输出目录，生成 T1/T3 的 13 行合成证据报表。两版原生方法、数据和当前适用边界见 [第一批验收](FIRST_PAPER_BATCH_ACCEPTANCE.md)。[组件安装与扩展](../extensions/ADDING_A_COMPONENT.md)
