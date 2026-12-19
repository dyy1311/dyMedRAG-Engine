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

---

[索引与知识目录](09-index-and-wiki.md) · [主循环与回答模式](11-agent-and-modes.md)
