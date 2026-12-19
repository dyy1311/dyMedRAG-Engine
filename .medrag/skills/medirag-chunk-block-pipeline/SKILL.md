---
name: medirag-chunk-block-pipeline
description: Review and resolve MediRAG blocks before slicing. 区块审核、裁决、失败恢复。
---

# 切片前的区块审核

[English](SKILL.en.md)

只读 corpus/ingest，生成区块、审核记录、版本、总账和报告。教材与临床资料、文献与前沿资料使用不同入口，共用一份总账，串行执行。

1. 核对[层与范围](references/tools-and-contract.md)。新建独立副本，预演指定篇号。核对费用、凭据和外发范围。每次模型调用前检查 ~/.local/state/medirag/ 下的 no_llm.stop 和 l14_final.stop，存在即停。
2. 按[审核流程](references/workflow.md)完成解析、初审、终审、放回、出门、总账回写和质检。初审和出门使用 Flash，终审使用 Pro。
3. 核对全部出门分歧。报告未决原因、篇号、运行号和数量，人工决定优先。未经授权不得代判。按[恢复说明](references/failures.md)处理缺件和版本变化。确认零未决、指纹一致、状态 ready、无阻塞且严格预演通过，交回[建库流程](../medirag-ingest-to-wiki/SKILL.md)。
