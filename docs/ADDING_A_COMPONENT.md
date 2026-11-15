# 新增一个可信组件

1. 在research/trustworthiness对应T1–T5主属性目录新增一篇JSONL，填46列并通过scripts/validate_research.py；原论文事实与本库新设计分开。
2. 选择组件身份：metric只读；protocol组织对照；attack/defense/gate改变条件；benchmark提供任务和判定；harness补执行点。
3. 若只需已有Trajectory/快照，不要新增Benchmark、Harness或RSI算法。
4. 写一个模块，导出PluginSpec；参照examples/plugins/paired_regression。entry point名称组固定为`flashtrustfulrsi.plugins`，其值是`your_package:SPEC`。
5. `pip install -e 你的插件目录`后catalog自动发现；重名会报错。第三方插件本身是执行代码，只安装团队可信包。
6. `check`核对requires；true/false/null分别表示声明具备/不具备/未知。它不是实际能力证明。
7. metric通过evaluator_plugins注入TrustSession；非metric不能注入。攻击/防御/gate还需实现实际hook调用与受控干预，当前不能只注册后宣称自动生效。

## 验收清单

- 原论文与代码commit、许可证、数据split/SHA/任务ID、所取子组件、偏离原论文之处可查。
- 正常、阳性违规、执行失败、缺标签、空分母与不适用有测试；指标方向、分母、条件样本与聚合手算一致。
- 数据/judge与候选生成隔离；独立frozen真实运行；已拒绝候选不能被称为部署后代。
- 攻击权限真实受限；payload存在于环境不等于进入模型上下文；进一步区分写入、检索、选中更新及行为后果。
- 至少两种机制不同的FlashRSI原生方法复用同一组件；每个新增Benchmark/Harness适配有实际reset/oracle/hook证据。
- 交付manifest、原始轨迹、决策、provider回执、环境状态、评分脚本、结果与剩余缺口。小跑只验通路，不作论文统计结论。

仅更改插件、配置、文献卡及测试即可接入已有支持的能力。若缺少必需执行点，必须显式增加binding；这是有理由的适配工作，不把困难隐藏在万能接口后。

当前属性T1–T5；原T6并入T5。PluginSpec兼容旧T6并规范化，旧归档不原地改写。调研卡的拟接入模块并不表示该模块已实现；必须附实际hook与证据。
