---
name: medirag-corpus-pipeline
description: Fetch, register and verify authorized MediRAG sources. 资料收件、清洗、质检、登记和归档。
---

# 来源与收件

[English](SKILL.en.md)

外部 Agent 使用同版工具，先核对资料版本、许可、署名、目标及允许出网的范围。已有库先完整巡检，首次建库先登记首篇。不要覆盖工具和登记表。

1. 按[收件说明](assets/inbox/README.md)逐篇预演。开发期特批须用户指定并保留真实许可，单列报告。密钥不进命令或报告。
2. 按[处理流程](references/workflow.md)和[工具与配置](references/tools-and-config.md)清洗、质检、登记。整部作品用一个身份。未通过不准入，不因配额降标准。
3. 用[追溯表](references/index-and-tests.md)对账。列出接收、移动、拒收、待分类、待复核、失败和未测项。合格篇交给[区块审核](../medirag-chunk-block-pipeline/SKILL.md)。药品目录更新定位库，安全段更新投影。
