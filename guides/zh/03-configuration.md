# 03 · 配置与隐私

[English](../en/03-configuration.md) · [目录](README.md) · [MediRAG](../../README.md)

将 .env.example 复制到同一工程根目录的 .env，避免覆盖已有文件。进程环境优先。各工程独立配置，改后重启。禁止提交含地址或凭据的本地设置。

| runtime.providers | 模型 / Model | 环境变量 / Variable |
|---|---|---|
| embedding | qwen3-vl-embedding | DASHSCOPE_API_KEY_FOR_MEDIRAG |
| embedding_baseline | BAAI/bge-m3 | MEDIRAG_EMBED_KEY |
| rerank | qwen3.7-text-rerank | DASHSCOPE_API_KEY_FOR_MEDIRAG |
| llm_wiki | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm_final | deepseek-v4-pro | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm_for_thought_chain | deepseek-flash | DEEPSEEK_API_KEY |
| llm_session_main | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm_portrait_chain | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm_analysis_chain | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |
| llm_archive_change | deepseek-flash | DEEPSEEK_API_KEY_FOR_MEDIRAG |

在 runtime_config.yaml 中为 embedding 和 rerank 分别填写本人获准的 DashScope API 根地址（含 /api/v1），两项出厂为空。核对模型访问权、嵌入维数 1024 和 vector_store.url。DeepSeek 使用 https://api.deepseek.com 。不要切模型混用既有向量。

runtime.audit.enforce_cloud_fields 默认 false。设 true 会拒绝命中禁键的整次请求，仍不会擦除自由文本里的身份信息。模型、重试、摘要和审核可计费。不要写入真实身份或未经许可的材料。

tools/frontend/frontend_config.yaml 的 port、shell_port、user_port 默认 8765、8766、8767。调试端口变化同步修改 web/console.config.json。Vite 启动时读取登录端口，换端口后重启。用户数据在 ${XDG_DATA_HOME:-$HOME/.local/share}/medirag。保护整个目录、密钥和备份。脚本日志 /tmp/medirag-run 和诊断记录可能敏感。

[本地数据目录与导出范围](assets/local-storage.svg) · [健康档案图解](05-health-records.md)

---

[系统架构](02-architecture.md) · [账号、问答与像素诊疗室](04-accounts-and-chat.md)
