---
name: medirag-ingest-to-wiki
description: Build, verify, restore or revise a MediRAG library from authorized inputs. 从获准资料建库、验证、装载与修订。
---

# 从一篇教材建库

[English](SKILL.en.md)

用外部 Agent 从工程根操作。先报告授权范围、资料版本、目标目录、服务地址归属、空间、变量名、预计费用和外发范围。只允许一个写入者。不要输出密钥或复制账号数据。

1. 首装按[首篇教材](references/first-book.md)创建独立目录。在已初始化的目录从第二步开始。先看[收件](../medirag-corpus-pipeline/SKILL.md)，指定 CNXML 书目先[转换](references/cnxml.md)。
2. 核对真实许可，用户指定的开发特批另填 license_status=demo。执行[区块审核](../medirag-chunk-block-pipeline/SKILL.md)。每次模型步骤前检查停止文件。初审、出门和摘要使用 Flash，终审用 Pro。
3. 未决先报告，保留人工决定，只有明确授权才补空。未决、质检失败或版本不符的篇目停止。通过后严格切片，核对两路命中、目录、定位、原文与指纹。
4. 已有库在副本[更新](references/workflow.md)或[同名修订](references/first-book.md#同名教材正文修订)。授权成品按[装载与恢复](references/local-install.md)。目录异常按[指定篇目治理](../medirag-wiki-tree-gov/SKILL.md)。保留原服务，列出失败项、费用和未测层。
