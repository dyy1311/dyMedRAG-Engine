# 更新已有库

[English](workflow.en.md)

独占副本和独立 Qdrant，保留原服务。新建见[首篇教材](first-book.md)，授权装载见[恢复](local-install.md)。先核对权限、费用、空间、指纹与版本。逐条运行，异常即停。

```bash
python -m tools.corpus.qa.corpus_patrol --mode full
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
```

同名修订按首篇最后一节，使用新的审核批次，完成[审核](../../medirag-chunk-block-pipeline/SKILL.md)并清零未决。以下只适用于已登记稠密点，ID 为最终篇号。新增用首篇插入流程。每步前查停止文件。

```bash
python -m tools.vector.build_chunks --corpus "$ID" --require-ready
python -m tools.vector.build_chunks --corpus "$ID" --require-ready --apply
python -m tools.vector.build_embed --corpus "$ID" --workers 2
python -m tools.vector.build_embed --corpus "$ID" --workers 2 --apply
python -m tools.vector.build_index --corpus "$ID" --replace
python -m tools.vector.build_index --corpus "$ID" --replace --apply
python -m tools.vector.build_sparse --corpus "$ID"
python -m tools.vector.build_sparse --corpus "$ID" --apply
python -m tools.wiki.build_abstract --corpus "$ID" --workers 4 --apply
python -m tools.wiki.disclose --corpus "$ID" --level 1
python -m tools.wiki.scan_dirty --book "$ID"
```

替换先写新点并回读，再移除过期点。中断核对端点和指纹，重跑同一替换，禁止改用插入。遇 429 等待后用单线程。目录结构变化时摘要加 --force。摘要全部完成再执行首篇第五步与双索引抽检。仅更新药品目录时刷新定位库，安全段变化时执行 python -m tools.retrieval.build_l2_safety --apply。未改篇也须抽查，切换失败恢复旧服务。
