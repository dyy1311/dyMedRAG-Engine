# 03 · Configuration and privacy

[中文](../zh/03-configuration.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Copy .env.example to .env at the project root without overwriting existing settings. Process variables win. Configure each workspace separately and restart after changes. Keep credentials and private endpoint edits out of commits.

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

In runtime_config.yaml supply the authorized DashScope API root including /api/v1 for both embedding and rerank. Both ship blank. Check model access, the 1024 dimensions and vector_store.url. DeepSeek uses https://api.deepseek.com . A different embedding model requires a separate rebuild.

runtime.audit.enforce_cloud_fields defaults to false. Setting it to true rejects whole requests containing prohibited keys. Free text can still identify people. Models, retries, summaries and review may incur charges. Avoid real identities and unauthorized text.

Defaults for port, shell_port and user_port in tools/frontend/frontend_config.yaml are 8765, 8766 and 8767. Match the debug port in web/console.config.json. Restart Vite after changing the sign-in port. Protect the entire ${XDG_DATA_HOME:-$HOME/.local/share}/medirag directory, keys and backups. Treat script logs in /tmp/medirag-run and diagnostic records as sensitive.

[Local data directory and export contents](assets/local-storage.svg) · [Illustrated health records guide](05-health-records.md)

---

[Architecture](02-architecture.md) · [Accounts, chat and Pixel clinic](04-accounts-and-chat.md)
