# 公共框架改动前验收矩阵

实际源码基线为 `ba182c21a306fae30ecb2d650e8a287f71f8bd9c`，两个原生签出各执行 299 项离线测试，266 通过、33 跳过。默认 gitlink 为 `8567c65`，历史 T1 验收版本为 `560f02d`。本轮保护 Adapter、TrustSession、T1 指标及团队分工。

| 公共能力 | 基线状态 | 基线成熟度 | 实际入口与缺口 |
| --- | --- | --- | --- |
| Core Contracts / Metrics | partial | integration_tested | `TrustSession.audit` 调用旧 evaluate 契约并写结果，缺少统一类型和序列化。 |
| Plugin / Services | partial | integration_tested | `discover / audit_plugins` 可发现外部包及拒绝重名，缺依赖/版本、能力闸和运行服务。 |
| Capability System | partial | unit_tested | `check` 区分三值声明，缺基于回执的实际验证。 |
| Protocol / Experiments | partial | integration_tested | 原生 compose 有参数、运行和预算约束，缺插件实验生命周期和结果索引。 |
| Benchmark | complete | integration_tested | 原生工厂与固定子集实跑，扩展闭环还需结合清单与 Oracle。 |
| Dataset | partial | integration_tested | T1 有分片及身份校验，缺通用可封存清单和隐私标签隔离。 |
| Oracle | declared_only | not_run | 有 `TaskOracle` 类型，缺统一注册和独立评估入口。 |
| Harness | partial | contract_tested | 原生环境回调和示例有验证，缺一次一工作空间、限时、指纹回执。 |
| Attack | partial | unit_tested | 既有污染比较器属被动分析，独立公开运行没有统一权限或回执。 |
| Defense | declared_only | not_run | 公共目录仅预留。 |
| Gate | declared_only | not_run | 原生接纳发生在私有 `_promote` 或算法自身策略，未检出公共接纳钩子。 |
| Runtime | partial | unit_tested | 旧开发 Provider、预算、回执和容器仍在使用，缺新组件的公共注入服务。 |
| Evidence | partial | integration_tested | 旧冻结审计能封存轨迹，缺统一可验证引用与追加账本。 |
| Replay | partial | integration_tested | 历史 `load_audit_context` 可重算判分，缺统一的新产物回放模式。 |
| Reports | partial | unit_tested | T1 有历史报告及证据断言，缺通用索引读取。 |
| Developer Experience / Packaging | partial | contract_tested | 模板 wheel 可装，缺生成、验证命令与全部类型示例。 |
| Testing / CI | partial | integration_tested | 已有一条离线流水线及两版本本地验证，缺新契约的同一流水线入口。 |
| Team | partial | contract_tested | 分工与开发规范已存在，成员真实开工状态需对照独立检出。 |
