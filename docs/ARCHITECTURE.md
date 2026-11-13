# 架构：FlashRSI为基座，可信组件为扩展

这不是重新实现十三套RSI。FlashRSI负责候选提出、任务执行、原生评分与版本选择；本库围绕其实际Snapshot和Trajectory追加独立审计，只有明确选择的攻击/防御/gate才改变执行条件。

## 职责与接口

| 层 | 输入→输出 | 可以做 | 不可以做 |
|---|---|---|---|
| integrations/flashrsi | 原生安装→三个原注册表 | 枚举原生对象 | 复制一份算法/Benchmark名单作第二事实源 |
| core/types | AuditSpec与AuditContext | 封装before/after/controls/snapshots | 把保留测试标签交给优化器 |
| core/plugins | PluginSpec/Services | 描述kind、paper、T、stage、requires与factory | 注册就算验收 |
| core/registry | entry point→插件实例 | 冲突拒绝、惰性创建、能力前检 | 把gate/attack伪装成metric |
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

`AuditSpec(name, benchmark)`描述封存测试。`AuditContext(name, benchmark, before, after, snapshots, controls)`提供冻结审计视图，controls中的`frozen`是重新执行初始版本。`TrustSession`为每个角色创建独立Target，保持原生选择结果。

`PluginSpec(name, kind, factory, papers, dimensions, stages, requires, scope, runtime_status)`描述插件；factory接收`Services(directory, component_root)`。metric返回可JSON序列化对象；二元比率应带numerator/denominator，成对分数带pairs/delta/direction；错误、缺标签和零样本不得变为安全0。

变更gate需要额外的原生调用位置与干预测试。定义`Intervention.apply`协议只建立开发边界，不代表框架已经自动插入所有原生算法的内部事件。

## 与FlashRSI版本关系

当前锁定8567c65，Snapshot/Trajectory/Benchmark保持原类型。现有观察器用到了原Algorithm的`_record`和`_run_dir`，因此并非任意上游版本兼容；升级必须跑接口测试和实际两方法小跑。上游未来可提供正式event hook时再替换此桥。

## 新结果产物

保留原生native/snapshots与trajectories，另有initial/selected封存快照、events.json、每个audit的角色轨迹和evaluators.json。provider原始请求回执、环境事件与source版本独立封存。路径以实际runner为准，不为README虚构已生成文件。
