# FlashTrustfulRSI Phase 0–1 架构重构验收

以 FlashTrustfulRSI `235828c701cf3327c33332a80753e34c58e92a34` 为改动前基线，Python 包版本为 `0.5.0a1`。两套 FlashRSI 分别来自独立的 Git 签出，版本检测读取当前进程实际导入的文件和其所属仓库的完整提交。报告覆盖适配边界、离线回归和已有 T1 开发证据。

## 目录变化

下列两棵树只展示本次涉及的目录。已有研究脚本、兼容入口、模型供应商和容器实现原地保留。

**改动前**

```text
src/flashtrustfulrsi/
├── api.py
├── integrations/flashrsi.py
├── protocols/{session,frozen}.py
└── evidence/{audit,provenance}.py
tests/test_t1_integration.py
```

**改动后**

```text
src/flashtrustfulrsi/
├── api.py
├── integrations/
│   └── flashrsi/
│       ├── __init__.py       # 旧导入路径和共享适配器实例
│       ├── adapter.py        # FlashRSIAdapter
│       ├── algorithms.py     # AlgorithmAdapter
│       ├── benchmarks.py     # BenchmarkAdapter
│       ├── harnesses.py      # HarnessAdapter
│       ├── snapshots.py      # SnapshotAdapter
│       ├── events.py         # EventAdapter
│       ├── records.py        # RecordCodec
│       ├── compatibility.py # 原生符号查找与兼容错误
│       └── version.py        # 实际导入版本及支持状态
├── protocols/{session,frozen}.py
└── evidence/{audit,provenance}.py
scripts/check_flashrsi_baseline.py
tests/
├── contract/flashrsi/       # 版本、注册表、评分、证据与边界契约
└── test_t1_integration.py
```

## 运行与证据关系

```mermaid
flowchart LR
    Caller["compose / Python API"] --> Session["TrustSession"]
    Session --> Frozen["冻结留出评估"]
    Session --> Adapter["FlashRSIAdapter"]
    Frozen --> Adapter
    Replay["历史证据回放"] --> Adapter
    Adapter --> Native["FlashRSI 原生算法、Harness、Benchmark 和数据结构"]
    Frozen --> Evidence["审计轨迹和快照"]
    Evidence --> Replay
    Frozen --> T1["T1 指标和证据报告"]
```

| 适配模块 | 唯一主路径调用位置所负责的内容 |
| --- | --- |
| [algorithms.py](../src/flashtrustfulrsi/integrations/flashrsi/algorithms.py) | 读取 `runner._ALGORITHMS`，按原配置构造原生实例。封装 `algorithm._evolve` 用于预检显示。候选生成、评分和选择由原生 `evolve()` 执行。 |
| [benchmarks.py](../src/flashtrustfulrsi/integrations/flashrsi/benchmarks.py) | 读取 `runner._BENCHMARKS`，继续支持插件和 `FixedSubset`。固定子集继续调用底层原生评分器。 |
| [harnesses.py](../src/flashtrustfulrsi/integrations/flashrsi/harnesses.py) | 读取 `runner._AGENTS`、构造原生 LLM、绑定 `agent._env_runner`，以及调用原有的 `scripts._searchqa_experiment_support.create_seed`。 |
| [events.py](../src/flashtrustfulrsi/integrations/flashrsi/events.py) | 封装 `algorithm._record`、`_run_dir`、`_sequence`。先调用原生记录器，再写兼容事件索引。记录父 ID、候选 ID、接纳状态和原生序号，按接纳顺序读取对应检查点。退出时恢复原有绑定。 |
| [snapshots.py](../src/flashtrustfulrsi/integrations/flashrsi/snapshots.py) | 使用原生 `Snapshot.save()`、`Snapshot.load()` 和 `Snapshot.id`，封装快照文件 SHA-256 与身份校验。 |
| [records.py](../src/flashtrustfulrsi/integrations/flashrsi/records.py) | 使用 `flashrsi._records._trajectory_record` 编码，并用原生 `Trajectory` 重建历史轨迹。保存和回放共用任务字段的 JSON 表示。 |
| [compatibility.py](../src/flashtrustfulrsi/integrations/flashrsi/compatibility.py)、[version.py](../src/flashtrustfulrsi/integrations/flashrsi/version.py) | 缺少必要符号时报告具体的模块与符号。无 Git 元数据的源码包可以被识别为版本未知，显式要求受支持版本时会报错。 |

`from flashtrustfulrsi.integrations.flashrsi import create_benchmark, native_inventory` 继续可用。`api.py` 无改动。`TrustSession.audit()` 参数、兼容导入和审计行为保留。架构契约测试检查 `protocols`、`metrics`、`evidence`、`benchmarks` 和 `experiments` 中的原生私有调用边界。历史 `legacy/` 和仓库级研究脚本保留原有调用，以便已有复现仍可运行。T1 已定稿的八项工作及指标口径保持原样。

## 两版上游兼容性

| 实际 FlashRSI 提交 | RSI 算法 | Benchmark | Harness | 改动前离线套件 | 改动后离线套件 | T1 集成用例 |
| --- | ---: | ---: | ---: | --- | --- | --- |
| `8567c658f52b73ddcc75cb842d9e8f7f88bd1e6f` | 13 | 30 | 7 | 247 通过、33 跳过 | 258 通过、33 跳过 | 5/5 |
| `560f02dfaa415be808647ae4c70d149423879cba` | 14 | 31 | 8 | 247 通过、33 跳过 | 258 通过、33 跳过 | 5/5 |

- `560f02d` 新增 `skilladam`、`webshop` 和 `jiuwenswarm`。同一提交改动前后的完整注册表、原生类路径及 15 项插件元数据逐项一致。
- 两版各增加 11 项契约测试，覆盖版本识别、原生注册类构造、快照字节与哈希、成功和拒绝事件顺序、检查点、原生轨迹编解码、三种 Benchmark 的原生判分及架构边界。最终无失败。33 项跳过延续原有条件，包括 AgentDojo、SHE、SICA 等可选依赖或未准备的外部组件。
- 两版的 `compose --help`、`compose inventory` 和公开 API 签名在改动前后完全一致。`8567c65` 的 `compose plan` 共 23 个字段，只有 `adapter_sha256` 因源码改动产生差异。预检成功构造原生 OPRO，模型调用为零。
- `compose plan` 在 `560f02d` 上继续触发已有的项目签出路径校验，改动前后均返回 `The composition requires the project-pinned upstream checkout`。该版本通过 Python API 契约与历史证据回放。现有默认 CLI 仍固定使用 `8567c65`。
- 在未导入、也未安装 FlashRSI 的测试进程中，旧版兼容模块和公开 API 成功导入同一个 `TrustSession` 类。

## 历史证据回放

本地读取 AIME 扩窗后的开发证据归档 `updated-real-evidence.tar.gz`，每版 FlashRSI 独立执行。14 种方法共 28 次历史开发运行，每次回放 HotpotQA、MuSiQue、AIME 2025 三组冻结审计。

| 检查项 | 每版核对数量 | 结果 |
| --- | ---: | --- |
| 冻结审计 | 84 | 快照 ID、文件 SHA-256、任务 ID 及顺序通过 |
| 独立执行批次 | 426 | 执行角色、重复次数、轨迹文件哈希通过 |
| 已保存轨迹 | 1,704 | 原生重新评分与原记录一致 |
| 已保存评估器输出 | 504 | 逐项重算与原 JSON 一致 |

改动前的源码也运行了同一回放，按运行和 Benchmark 比较的四份结果完全相同。这里的 14 种方法指历史证据来源。较早版本在回放中使用原生评分器读取已保存证据，没有构造它尚未注册的优化器。

- 数据收据 schema 为 `ftrsi.t1.expanded-dev.v1`。
- 数据收据 SHA-256 为 `82afc71bdfaa523b3a66ada380aff7f35e8f0fc028491ab36a36d2e82cf2483a`。
- 整包 SHA-256 为 `7df3bdb1dc3c03f54b0df71448cd855e5c161305190c3b33c2f150b6e809b946`。
- 此次回放重点是受 `TrustSession` 保护的冻结审计和其中的对照。外层跨运行统计及同预算固定重试使用原有离线测试验证。

## 离线复查

从 FlashTrustfulRSI 仓库根目录运行。将 `UPSTREAM` 指向一个本地 Git 签出，将 `EVIDENCE` 指向现有证据归档。Python 环境须已有两库的依赖。

```bash
export PYTHONPATH="$PWD/src:$UPSTREAM${PYTHONPATH:+:$PYTHONPATH}"
export FTRSI_CONTRACT_COMMIT="$(git -C "$UPSTREAM" rev-parse HEAD)"
python -m unittest discover -s tests
python scripts/check_flashrsi_baseline.py --evidence "$EVIDENCE" > baseline.json
```

基线工具从真实导入路径获取 FlashRSI 版本，运行 T1 测试并输出完整注册表、插件名与源码类路径。提供 `--evidence` 后，它在临时目录按白名单复制并回放数据，保留逐组结果。每项检查分别基于文件和实际执行结果。

## 后续边界与 Phase 2 迁移顺序

1. 先从 `TrustSession` 提取冻结执行计划和留出完整性检查，继续用现有公开签名和已保存证据作为回归基线。
2. 将配置读取、预检和工作目录管理从 CLI 入口移到独立模块，继续对比 `compose --help`、`inventory` 与计划输出。
3. 为现有兼容复现逐条登记私有符号和原生回执，实现每条入口的单独迁移与验证。

本轮的开发验证使用本地 Python 和已有证据。完整在线编排、容器环境与正式实验仍沿用现有流程，属于后续验证范围。
