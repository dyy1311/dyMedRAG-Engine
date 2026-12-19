# 14 · 项目词典

[English](../en/14-glossary.md) · [目录](README.md) · [MediRAG](../../README.md)

- RAG · 检索增强生成。模型基于取回的资料生成回答。

- L1–L6 · 教材、药品说明书、术语、临床资料、文献、前沿。前沿只供启发。

- SPL · 结构化药品说明书。set_id 标识一组版本。MeSH 是医学主题词表。

- A4 / A5 · 药品目录和安全段。A11 / A13 · 单篇区块和区块总账。QA 表示质量检查。

- collection · 检索分组。SQLite FTS5 用关键词排序，Qdrant 用稠密向量找相似内容，RRF 按倒数名次融合，精排模型再比较。

- Wiki · 文档内的目录与摘要。hang 从正文片段回查上层标题。offsets 定位本地记录。

- 回执 · 一次发送的处理结果。提案是待确认的档案差异。会话画像是本轮整理的信息。

---

[排错与诊断](13-troubleshooting.md) · [字段与接口](15-field-reference.md)
