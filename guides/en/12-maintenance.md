# 12 · Updates, migration and rollback

[中文](../zh/12-maintenance.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Quiesce writers before copying. Preserve sources, registrations, blocks and reviews, vector files, dictionary, config and a matching Qdrant snapshot. Back up users separately and protect keys and phrases. Use an exclusive replica and separate vector service for changes. Keep the current service available.

Use _revision for [same-name revisions](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.en.md). Stop on source or license conflicts. Review under a fresh run ID and follow the [replacement sequence](../../.medrag/skills/medirag-ingest-to-wiki/references/workflow.en.md). For authorized migration see [restore](../../.medrag/skills/medirag-ingest-to-wiki/references/local-install.en.md).

Use --replace for existing dense points. Never delete old points first. Check old and new terms and unaffected documents. Refresh offsets after abstracts. Sign out, stop the previous writer and switch the complete version including endpoints. Restore the previous set together to roll back. Model charges and committed records survive code rollback.

---

[Agent and answer modes](11-agent-and-modes.md) · [Troubleshooting and diagnostics](13-troubleshooting.md)
