# 02 · 系统架构

[English](../en/02-architecture.md) · [目录](README.md) · [MediRAG](../../README.md)

外部 Agent 审核资料。用户保留许可、经费和终裁权限。建库写文件和双索引。内置医学 Agent 只能查询，不能运行建库命令。

![MediRAG](assets/architecture.svg)

[PNG](assets/architecture.png) · [SVG](assets/architecture.svg) · [一次查询流程图](11-agent-and-modes.md)

对话与像素诊疗室共用登录壳和用户服务。网页把 /home-api 交给登录壳，独立调试请求 /api 交给调试服务。登录壳管理名单和用户进程。主循环决定请求哪些工具，宿主验证授权、模式、证据编号和输出，执行检索与写入。

本机保存会话、档案、原文与索引。嵌入接收正文或问题，精排接收查询和候选，语言模型接收审核材料、目录或选中的会话上下文。用户勾选确认后才把对话提案写入固定档案。

---

[首次运行](01-quick-start.md) · [配置与隐私](03-configuration.md)
