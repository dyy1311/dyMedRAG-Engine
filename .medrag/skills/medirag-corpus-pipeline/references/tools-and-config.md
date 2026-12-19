# 工具与配置

[English](tools-and-config.en.md)

从独立目录运行 python -m tools.corpus.领域.模块 --help 查看支持参数。fetch.fetch_http 按直链取件，parse.parse_pdf、parse.parse_epub、parse.parse_cnxml 和 parse.parse_spl_v2 分别处理对应格式。核对外部解析依赖。清洗保留教学正文、单位与引文。qa.qa_corpus 按资料档检查，qa.audit_fields 检查跨文件字段，qa.corpus_patrol 巡检完整性与时效。

在 corpus_config.yaml 核对目录、来源、疾病谱、许可、清洗与质检参数。完整登记需核对原件、解析、清洗、准入路径、来源、年份和主辅。噪声率、结构、重复、图片与引文分开看，查重不会自动删除。检查截断。常规批次通过率至少 99.5%，抽样零致命问题，保留报告。药品的目录与栏目分开维护。详见[首篇](../../medirag-ingest-to-wiki/references/first-book.md)。
