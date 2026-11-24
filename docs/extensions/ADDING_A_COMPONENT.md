# 新组件接入

新组件可通过 `flashtrustfulrsi plugin scaffold` 和 `plugin validate` 生成并离线验收。版本化接口、Evidence API 和安装示例见 [公共框架验收](../architecture/04_FINAL_FRAMEWORK_ACCEPTANCE.md)。

## 1. 先选交付物

| 论文提供什么 | 写到哪里 | 交付时提供 |
| --- | --- | --- |
| 被动指标或证据报告 | `metrics/t*/` 或 `evidence/` | 输入、计算公式、分母、缺失条件和输出 JSON。 |
| 新任务数据或独立判定 | `benchmarks/` | 任务 ID、split、数据出处与许可。复用原生 Benchmark 时保留其 `grade()`，附加的风险判定注明证据来源。 |
| 条件、次序、对照及跨运行流程 | `protocols/` | 预先确定的流程、独立对照、运行预算和复算规则。 |
| 运行时干预或防御 | `attacks/` 或 `defenses/` | 条件、权限、能力和验证实际生效的回执。由专用 runner 调用。 |
| 接纳策略 | `gates/` | 明确使用的候选与评估集合，记录真实的接纳事件和对照。 |
| 既有 Agent 的运行绑定 | `harnesses/` | reset、环境类型、已验证能力和原生轨迹。 |

每篇工作先填写 [集成卡 YAML](../../research/templates/paper-integration-card.yaml)。已有论文索引继续按可信属性保存，每篇工作可以对应多个独立组件。

## 2. 从一个被动组件开始

实现 `name` 和 `evaluate(context)`。输入 `AuditContext` 来自完成后的冻结评估，包含前后轨迹、快照身份、可用对照和回执。返回可序列化的字典。缺关键标签时返回 `not_applicable` 和原因，并保留已知分母。

`PluginSpec` 只描述组件及其工厂。工厂接收 `Services`，包含输出目录、可选上游组件根目录和配置。类型有 `metric`、`report`、`protocol`、`attack`、`defense`、`gate`、`benchmark`、`harness`、`oracle`。原生 RSI 算法继续通过 FlashRSI 注册表配置。运行契约见 `core/contracts.py`，已有 `core.plugins` 导入仍有效。

示例包用 Python entry points 注册三个组件，无须修改 Core、主库注册表或 `TrustSession`。只有在自己的开发环境安装示例包后才出现在插件目录。[可运行示例包](../../examples/plugins/template/README.md)

```bash
python -m pip install --no-deps --no-build-isolation -e examples/plugins/template
python -m flashtrustfulrsi catalog
python -m flashtrustfulrsi check --plugins example-evidence-coverage \
  --capabilities examples/trust/qa-context.json
```

`check` 的 `declared_ready` 表示声明齐全。执行测试后再写 `unit_tested` 或 `contract_tested`，真实轨迹及跨方法证据分别写 `runtime_verified` 或 `cross_method_verified`。外部数据或环境缺失时填 `blocked`，未运行填 `not_run`。已有模型响应的离线回放可证明评分复算，新的运行兼容结论需要对应的运行证据。

## 3. Benchmark 和 Harness 示例

- `example-two-labels` 新增两条合成任务，实现原生 `Benchmark.load()`、`grade()` 并返回原生 `Results`。用 `create_benchmark` 和 `ids_by_split` 可将它固定到一个测试子集。
- `example-context-binding` 复用调用者提供的原生 Agent，在适配层挂接 supplied-context 环境，显示不具备记忆写入和工具结果能力。
- 两者可通过准备好的 Python 合作者使用。默认 `compose` 的原生 Benchmark 和 Harness 校验仍遵循已有范围。实际外部环境、任务资源、权限及隔离验收属于后续迁移。

## 4. 提交前验证

```bash
python -m unittest discover -s tests -p 'test_extension_template.py' -v
python scripts/validate_research.py
```

组件 PR 应包含一个成功样例、一个缺失或异常样例、具体分母、Native Benchmark/环境条件，以及证据路径和用途。跨方法验证应使用同一输入契约和对照，不为每个算法复制指标实现。

## 5. 第一批组件的实际入口

| 我想增加 | 最小接法 | 验收重点 |
| --- | --- | --- |
| 一项只读指标 | 实现 `evaluate(AuditContext)`，返回结构化结果，组件声明写 `metric`。现成例子是 `SequentialAudit`。 | 任务 ID/顺序相同，原生分数保留。用手算检查公式，输出分子、分母、值、状态、缺失原因和回执引用。 |
| 公共 Benchmark 子集 | 检查来源和哈希，按实验角色准备单独原生数据，适配层的 `create_benchmark` 绑定 `FixedSubset`。插件用 `benchmark`。 | 一正一反，确认判分来自原生。若原生要求容器或宿主评分，分别记录任务载入、评分接口和真实环境的状态。 |
| 新的研究协议 | 定义最少的输入和结果类型，复用配对、留出或既有证据组件。提交每个条件的输入、对照和回执。 | 任务、种子、预算、初始快照都可复核。独立执行角色的来源可追踪。 |
| 候选接纳门 | `gates/statistical.py` 接收预声明二元配对；`integrations/flashrsi/commit.py` 把回执接到单步 OPRO 的原生末端。 | 正反候选至少各一个。封存 `CandidateReview`、检查集和实际有效快照。拒绝或弃权后检查被挡版本未成为选中版本。 |
| Skill 治理 | 提供独立技能工件和路由回执，`RatchetLifecycle.curate` 返回活动视图，`restore` 恢复。 | 要求 `modify_skill`。记录治理前后活动列表、退役原因、缺失处和正常效用；进一步接原生 Harness 时验证实际路由变化。 |
| T3 已有证据 | 用 `TraceObservation` 绑定任务、版本、接触、留存、选择和后果；独立标签缺失时显式为空。 | 每一步有独立证据，原生任务失败单列。AgentDojo 同一个试验臂内匹配场景和任务。 |

T1/T3 合成示例可在仅安装 FlashTrustfulRSI 的环境中运行。两版原生执行和公开任务验收命令见 [第一批验收](../architecture/FIRST_PAPER_BATCH_ACCEPTANCE.md)。
