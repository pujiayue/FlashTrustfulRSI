# 离线插件模板

目录包含一个被动证据覆盖统计、两条合成任务及原生 Agent 的上下文绑定。示例的输出仅用于验证接口。安装后通过 `pyproject.toml` 的 `flashtrustfulrsi.plugins` 自动发现。

从工具库根目录运行 `python -m unittest discover -s tests -p 'test_extension_template.py' -v`。测试读取模板实际声明，创建隔离的发行版元数据并检验发现、原生任务执行和评分。脚本提供回答，运行不需要账号、模型服务或容器。[开发步骤](../../../docs/extensions/ADDING_A_COMPONENT.md)
