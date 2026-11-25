# Benchmark 与 oracle
FlashRSI 已支持的任务直接使用其 Benchmark 注册表，不复制类和数据下载器。
`create_benchmark()` 负责原生任务与插件的统一创建。可添加 `ids_by_split` 固定任务编号，`FixedSubset` 只筛任务并保留原生判分。
新可信任务才新增 Benchmark，并实现 task ID、split、grade、metric_directions。
安全 oracle 只返回有证据的数值；任务答错不自动等于安全违规；缺标签返回不适用。
AgentDojo 原生环境桥目前在 legacy/dojo_native_binding.py，仍可执行，尚未搬移有文件邻接依赖的运行层。
