# 09 · 索引与知识目录

[English](../en/09-index-and-wiki.md) · [目录](README.md) · [MediRAG](../../README.md)

示例为第一次创建独立实例。先确认名字、端口和数据目录未使用。复用已有实例时先核对归属与版本。Docker 只绑定本机。

```bash
docker run -d --name medirag-first -p 127.0.0.1:16440:6333 -v medirag-first-data:/qdrant/storage qdrant/qdrant:v1.20.0
curl -fsS http://127.0.0.1:16440/readyz
curl -fsS http://127.0.0.1:16440/collections
```

独立目录的 runtime_config.yaml 需要填写 vector_store.url（这里为 http://127.0.0.1:16440）与 embedding.base_url。确认新实例集合为空。严格切片要求 --require-ready。嵌入发送正文，按篇写稠密点和 SQLite FTS5 全文表，再用 Flash 生成章节摘要。

执行[首篇第 4、5 步](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.md)。中断核对已写账本，续跑第一个失败步骤。已写入后不再按空实例检查。核对原始章节、切片、节点、三项巡检和挂链，再回到第 06 章装载。

## 怎样核对切片和索引

完成切片、嵌入和双索引写入后，在独立建库目录执行三项巡检。使用该库自己的配置，先确认 Qdrant 地址和集合归属。

```bash
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
```

按集合核对切片文件中的可检索条目、SQLite FTS5 全文行和 Qdrant 向量点。总数一致时仍需抽查内容。若数量不符，先按篇核对切片版本、写入记录和目标集合，定位缺失或重复的条目。

从切片文件取一个 `text_id`，核对章节、源文件行号与正文。装载后用该段独有的短语做[检索测试](10-retrieval.md)，确认两路结果能回到同一来源。说明书安全段按 `set_id` 和栏目另行核对，单独计数。

---

[解析与审核](08-parsing-and-review.md) · [检索与文献依据](10-retrieval.md)
