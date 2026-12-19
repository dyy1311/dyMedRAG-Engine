# 资料处理流程

[English](workflow.en.md)

## 空项目

按[首篇教材](../../medirag-ingest-to-wiki/references/first-book.md)创建同版目录。只做收件可在登记与质检后停下。已有库先完整巡检。

## 获取与登记

按授权直链下载，独立核实指纹与许可。遇到登录页、错误响应或版本不符即停。保留 .part 供同版续跑，新版本换目标。已有文件直接[收件](../assets/inbox/README.md)。按书目[转换 CNXML](../../medirag-ingest-to-wiki/references/cnxml.md)。逐章资料先合并成作品并核对原文。

单篇 Markdown 走 prepare_textbook，预演后加 --apply。换版使用首篇指南的修订步骤。其余格式见[工具](tools-and-config.md)。需要手工登记时在独立库 registry_data.py 声明获准路径，不重复登记，不把元数据当正文。

## 对账

按首篇顺序刷新清单、层账、生命周期，核对字段与质量。文献先核实版本、资格、配额与豁免，再预演 python -m tools.corpus.archive.archive_literature，核对出库项后应用并 --verify。同步受影响层、归档和生命周期。下游只归档明确退役的篇号，普通替换不用 --drop-live。
