# Harness binding
复用 FlashRSI Target/Worker，不实现第八种同名运行器。
只适配可信组件所需的工具响应、记忆写入/读取、隔离重置等能力。
每个 hook 必须用真实事件验证；“有工具”不意味着存在任意工具拦截点。
