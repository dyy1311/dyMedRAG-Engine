# 08 · 解析与审核

[English](../en/08-parsing-and-review.md) · [目录](README.md) · [MediRAG](../../README.md)

收件号和最终篇号可能不同。以 prepare_textbook 输出为准。先预演再 --apply。检查原件、清洗稿、表格、行末数字和单位。首次登记后生成清单、层账和生命周期，再完整巡检。已有库先巡检，清单缺失时恢复同版备份。

逐条执行[首篇第 2、3 步](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.md)，用同一 RID 续跑。按[审核流程](../../.medrag/skills/medirag-chunk-block-pipeline/references/workflow.md)选择教材或文献路径。

初审和出门抽查使用 DeepSeek Flash，未决终审使用 Pro。每次模型步骤前检查 ~/.local/state/medirag/ 下 no_llm.stop 与 l14_final.stop。存在即停。检查 qa 和 integrity 报告及全部分歧。终审未决就暂停该篇，保留人工填写，只有明示授权才代判空项。完成后刷新指纹，质检仍须单独通过。

---

[来源与收件](07-source-intake.md) · [索引与知识目录](09-index-and-wiki.md)
