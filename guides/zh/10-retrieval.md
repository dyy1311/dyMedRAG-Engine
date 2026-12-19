# 10 · 检索与文献依据

[English](../en/10-retrieval.md) · [目录](README.md) · [MediRAG](../../README.md)

在装好资料的引擎根执行。把 QUERY 换成原文独有短语。先更新定位表，再查询。模型调用可能计费。

```bash
python -m tools.retrieval.offsets
QUERY=HEARTAX42
python -m tools.retrieval.probe --all --query "$QUERY"
```

核对 dense 和 sparse 名次、精排、text_id、标题和原文。用返回的真实编号运行 python -m tools.wiki.hang --text-id "$TID"。路由只选已建表，专业账号可展开摘录。向量近邻可能只是相似，零新增也可能是重复命中。核对当前版本与原文，尤其是限定条件和年份。

出厂 collections.l2.status 和 collections.l3.status 为 reserved。前者不提供药品安全段，后者仅用别名，不提供中英术语表扩写。只有备齐对应层才分别设 active 并重启。术语层需 retrieval.terms 指向的词表和 MeSH。说明书层需核对药品目录、栏目版本并执行 python -m tools.retrieval.build_l2_safety --apply。目录年份不能证明栏目最新，未检索到不能推断安全。

## 按说明书编号核对六段

[药物支链图](assets/drug-flow.svg) · [六段对照图](assets/safety-sections.svg) · [逐段阅读说明](11-agent-and-modes.md)

说明书库准备就绪后，在引擎根目录使用 `python -m tools.retrieval.fetch_safety --set-id "$SET_ID"`。先将 SET_ID 设为已核实的说明书编号。也可以改用 `--drug "$NAME"` 输入药名。两个选项只能选一项。命令行遇到多个候选会列出编号，核对药名与版本后再按编号查。

程序按同一 `set_id` 和栏目从本机 SQLite 读取，不经向量或全文排名。每栏按 `ordinal` 拼接非空原文。`ok` 只表示取到文本，`missing` 表示未检索到该段。未启用、缺库、药名未命中和多候选未解决需先处理，不能写成六栏都没有风险。

---

[索引与知识目录](09-index-and-wiki.md) · [主循环与回答模式](11-agent-and-modes.md)
