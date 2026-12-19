# 10 · Retrieval and evidence

[中文](../zh/10-retrieval.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

At the prepared engine root replace QUERY with a distinctive phrase from your source. Refresh lookup before searching. Model calls may incur charges.

```bash
python -m tools.retrieval.offsets
QUERY=HEARTAX42
python -m tools.retrieval.probe --all --query "$QUERY"
```

Check dense and sparse ranks, rerank, text_id, heading and source. Assign the returned ID to TID and run python -m tools.wiki.hang --text-id "$TID". Routing selects existing tables. Professional accounts expose excerpts. A nearest neighbor can be unrelated and zero new items may mean repeated hits. Check the current edition, qualifications and year.

The release sets collections.l2.status and collections.l3.status to reserved. Drug safety sections are unavailable. Disease routing uses aliases without bilingual glossary expansion. Set each to active and restart only after provisioning it. Terminology requires retrieval.terms and MeSH. For labels check the catalog and section versions and run python -m tools.retrieval.build_l2_safety --apply. Catalog year cannot establish section freshness. A missing result cannot establish safety.

---

[Indexes and Wiki](09-index-and-wiki.md) · [Agent and answer modes](11-agent-and-modes.md)
