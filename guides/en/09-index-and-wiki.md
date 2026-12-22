# 09 · Indexes and Wiki

[中文](../zh/09-index-and-wiki.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

For a new instance first check that name, port and storage are unused. Verify ownership and version before reusing any instance. Bind Docker only to loopback.

```bash
docker run -d --name medirag-first -p 127.0.0.1:16440:6333 -v medirag-first-data:/qdrant/storage qdrant/qdrant:v1.20.0
curl -fsS http://127.0.0.1:16440/readyz
curl -fsS http://127.0.0.1:16440/collections
```

In the library runtime_config.yaml set vector_store.url (here http://127.0.0.1:16440) and embedding.base_url. Confirm an empty collection list for first installation. Require --require-ready for slicing. Embedding sends text. Write dense points and SQLite FTS5 tables by document, then build chapter abstracts using Flash.

Execute [steps 4 and 5](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.en.md). Reconcile completed writes and resume at the first failure. After writing, use recovery checks instead of the initial empty-instance check. Verify chapters, chunks, nodes, three patrols and ancestor paths. Deploy via chapter 06.

## Checking passages against both indexes

After writing the passages, embeddings and both indexes, run these checks in the separate library directory. Confirm that its configuration points to the intended Qdrant instance and collections first.

```bash
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
```

For each collection, compare searchable passages in the text files with SQLite FTS5 rows and Qdrant points. Matching totals still call for a content check. If counts differ, compare passage versions, write records and destination collections by document to locate missing or duplicate entries.

Pick a `text_id` from a passage file. Check the chapter, source line numbers and text. Once loaded, [probe retrieval](10-retrieval.md) with a phrase unique to that passage and trace both results to the same source. Check drug safety sections separately by `set_id` and section name. Keep their counts separate.

---

[Parsing and review](08-parsing-and-review.md) · [Retrieval and evidence](10-retrieval.md)
