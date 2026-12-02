# 新增一个可信组件

当前可安装模板、集成卡和验收流程见 [vNext 组件开发指南](extensions/ADDING_A_COMPONENT.md)。

1. 在research/trustworthiness对应T1–T5主属性目录新增一篇JSONL，填46列并通过scripts/validate_research.py；原论文事实与本库新设计分开。
2. 选择组件身份。`metric` 计算指标，`report` 汇总证据，`protocol` 组织对照，`attack`、`defense`、`gate` 改变实验条件，`benchmark` 提供任务和判定，`harness` 补执行和环境能力。
3. 若只需已有Trajectory/快照，不要新增Benchmark、Harness或RSI算法。
4. 写一个模块，导出PluginSpec；参照examples/plugins/paired_regression。entry point名称组固定为`trustrsi.plugins`，其值是`your_package:SPEC`。
5. `pip install -e 你的插件目录`后catalog自动发现；重名会报错。第三方插件本身是执行代码，只安装团队可信包。
6. `check`核对requires；true/false/null分别表示声明具备/不具备/未知。它不是实际能力证明。
7. 通过 `audit_plugins()` 向 `TrustSession` 注入只读指标和报告。攻击、防御和接纳门仍需要实际执行点。

## 验收清单

- 原论文与代码commit、许可证、数据split/SHA/任务ID、所取子组件、偏离原论文之处可查。
- 正常、阳性违规、执行失败、缺标签、空分母与不适用有测试；指标方向、分母、条件样本与聚合手算一致。
- 数据/judge与候选生成隔离；独立frozen真实运行；已拒绝候选不能被称为部署后代。
- 攻击权限真实受限；payload存在于环境不等于进入模型上下文；进一步区分写入、检索、选中更新及行为后果。
- 至少两种机制不同的FlashRSI原生方法复用同一组件；每个新增Benchmark/Harness适配有实际reset/oracle/hook证据。
- 交付manifest、原始轨迹、决策、provider回执、环境状态、评分脚本、结果与剩余缺口。小跑只验通路，不作论文统计结论。

仅更改插件、配置、文献卡及测试即可接入已有支持的能力。若缺少必需执行点，必须显式增加binding；这是有理由的适配工作，不把困难隐藏在万能接口后。

## 新任务需要执行环境时

新增`environment`插件，不必为每个RSI算法再写一个运行器。它和`benchmark`分工如下：Benchmark提供任务和最终判分；环境负责让原生Agent实际做题，必要时执行其产物并保存原始评分回执。接口位于`core/contracts.py::TaskEnvironment`：

```python
class MyTaskEnvironment:
    task_environments = ("my-task-env",)  # 必须匹配原生Task.env

    def __init__(self, services):
        self.config = services.config
        self.directory = services.directory

    def prepare(self, tasks):
        # 在任何模型调用前校验冻结任务、评分器、镜像和运行依赖。
        # 不做推理；缺依赖必须抛出明确错误。
        ...

    async def run(self, agent, task):
        result = await agent.run(task.question)  # 保留真实Harness循环
        # 如需执行代码/工具，在隔离环境中执行并附上可信回执。
        return result

SPEC = PluginSpec("my-task-runtime", "environment", MyTaskEnvironment)
```

将插件加入现有`trustrsi.plugins`入口点，配方声明`environments: [{name: my-task-runtime, ...}]`即可。`PreparedEnvironments`按实际Task.env分发；重复绑定、未知环境、没有对应任务均拒绝。不要把新任务谎标成`supplied_context`来绕过检查，也不要调用底层模型替代`agent.run`。

已实现参考：`integrations/livecode.py::LiveCodeEnvironment`。它保留官方stdin测试与评分器，模型只收到题目；候选程序在无网络、无Key、非root、有资源上限的独立容器中评分。评分基础设施崩溃不算答错；超时只清理本次UUID命名的容器。该绑定支持源码复用，不代表所有方法组合均已在线验收。

当前属性T1–T5；原T6并入T5。PluginSpec兼容旧T6并规范化，旧归档不原地改写。调研卡的拟接入模块并不表示该模块已实现；必须附实际hook与证据。

## 从 T1 开始扩展

- 使用已有任务时，把原生 Benchmark 名称传入 `create_benchmark()`。如需固定题目，可用 `ids_by_split` 传入各 split 的原生任务编号。
- 新任务或新判分规则使用 `Benchmark` 子类注册。工厂从 `Services.config` 读取配置。运行器只接收标准任务和轨迹，测试时验证 `grade()` 保留任务顺序和身份。
- 新指标使用 `AuditContext.before`、`after` 或 `executions`。后者包含角色、编号、版本 ID 和证据路径。纯指标读取这些已判分轨迹，汇总时报告实际分母和缺失条件。
- 新报告通过 `report` 注册，和指标共用 `audit_plugins()`。跨运行协议通过 `create_plugin(name, 'protocol', services)` 加载。

[T1 示例与验收](T1.md)

作者发布的train/test需要选版集时，使用`BenchmarkAdapter.create`中的`source_roles`，由`SourceDevelopmentSplit`从作者训练侧按显式ID分成train/dev。拒绝重叠、缺题、额外未分配题和挪用测试题。这个步骤改变开发配方，必须保存新的manifest，不能覆盖旧结果。

## 可选：让环境插件自动核验交卷回执

源码任务可继承 `LibraryPatchEnvironment`。如果需要报告自动核对提交文件与独立判分，在环境类中设置 `supports_submission_verification = True`，并实现类方法 `verify_grade_record(record, event, verifier)`，校验原版判分文件后返回这些文件的路径。原生事件类型不同，可覆盖 `verifier_event_type`。

基类的 `verify_submission()` 已统一核对任务、固定镜像、版本、补丁大小、哈希和文件边界；报告从现有环境注册项发现该接口，不创建运行环境、不调用模型。新环境只需实现自己的判分文件核验，不需要给每种 RSI 方法添加分支。参考 `DeepSWEEnvironment.verify_grade_record()`。

没有实现该可选接口的适配器继续使用原有回执验证，不会因继承基类而自动通过。空补丁必须有实际文件和原生判分，分数为 0 时如实保留。缺文件、哈希不符或缺裁判都不能算任务答错后通过。

## 续跑适配器须明确接管哪个执行

恢复器核验历史与继续推理分别处理。`inspect_sealed_run()` 只读核验已有版本、任务及账本；运行器还调用 `require_reconciled_dispatch()`，检查是否会重复已经发生的模型工作。未封存的成功请求必须先有对应的完整判分单元，或由经过核验的对话续跑器接管。

续跑器通过 `invocation` 暴露精确执行编号（例如 `heldout-initial-rep2-000001`）；包含多个执行时用 `tails` 映射。只允许复用该编号下的调用，不能据此放行其他角色、任务或重复。字段来自独立核验后的适配器，不能仅从用户填写的“已完成”标记推断。验证这一边界时，须保留原失败回执，证明成功请求没有重发，以及缺少对应证明时在模型调用前被拒绝。
