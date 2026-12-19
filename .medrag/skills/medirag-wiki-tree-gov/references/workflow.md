# 修复单篇目录

[English](workflow.en.md)

用独占副本与同版工具，ID 为用户点名的篇号，逐条核对。

```bash
python -m tools.wiki.scan_dirty --book "$ID"
python -m tools.corpus.clean.heading_gov --list
python -m tools.wiki.verify_tree --book "$ID"
```

books.jsonl 初始为空，先确保只命中一个 corpus_id，ingest_path 与 profiles.yaml 的对应来源一致。缺配置、章数不符、输出空时停下。对比原文一级标题，编号小节可能是真标题。

```bash
python -m tools.corpus.clean.heading_gov --book "$ID"
python -m tools.corpus.clean.heading_gov --book "$ID" --apply
python -m tools.wiki.verify_tree --book "$ID"
```

刷新登记与指纹，重审区块。逐条核对编号列表后再放回。

```bash
python -m tools.chunk.qa.demote_list_headings --corpus "$ID"
python -m tools.chunk.qa.demote_list_headings --corpus "$ID" --apply
```

## 验收

零未决且质检通过才按[单篇替换](../../medirag-ingest-to-wiki/references/workflow.md)继续。结构变化时摘要加 --force。复查目录和原文，全部写完后核对并应用 --link-hash，运行 python -m tools.retrieval.offsets，验证原文行号、挂链与双索引。
