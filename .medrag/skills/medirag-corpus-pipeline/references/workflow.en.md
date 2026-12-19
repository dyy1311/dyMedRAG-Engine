# Corpus workflow

[中文](workflow.md)

## Empty project

Use the [first book](../../medirag-ingest-to-wiki/references/first-book.en.md) to create a separate workspace. The same workspace supports corpus-only processing. Stop after registration and QA if no index is required. Start an existing library with a full patrol.

## Acquire and process

For an existing library preserve a full copy and run `python -m tools.corpus.qa.corpus_patrol --mode full` first. Resolve missing files, license problems, unexpected hashes or invalid manifests. Never replace an existing manifest with an empty one.

For an authorized direct URL use an external staging directory and independently verified SHA-256.

```bash
python -m tools.corpus.fetch.fetch_http "$URL" "$STAGE/Model.md" --expected markdown --sha256 "$SHA256"
```

Check the version, actual text and license. Stop on a login page, error response or mismatch. Do not accept the downloaded file as its own reference digest. Keep .part for a same-target retry. Use a new path for a new edition. For a local source skip fetching. For CNXML follow [conversion](../../medirag-ingest-to-wiki/references/cnxml.en.md).

1. Preview and confirm [inbox intake](../assets/inbox/README.en.md). Resolve exceptions individually. Group chapters into a single work before registration. Verify chapter merges against the originals.
2. For an L1 Markdown textbook use `python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md`. Check the plan and repeat with `--apply`. Preserve source bytes. Use the [revision procedure](../../medirag-ingest-to-wiki/references/first-book.en.md#revise-a-book) for updates.
3. For other formats follow [tools and profiles](tools-and-config.en.md). Retain stage evidence. For manual registration only, declare the approved raw, parsed, cleaned and ingest paths in the target's `tools/corpus/manifest/registry_data.py` as specified there. Do not register metadata as text or duplicate an automatic registration.
4. Check quality text against the original. Inspect headings, lists, wrapped sentences, end-of-line numbers, references, credits, captions and table cells. Keep failures at quality. Verify licenses, years, grouping and roles.

## Reconcile and hand off

```bash
python -m tools.corpus.manifest.update_manifest
python -m tools.corpus.manifest.build_layer_manifests
python -m tools.corpus.manifest.build_layer_manifests --verify
python -m tools.corpus.manifest.build_lifecycle_index
python -m tools.corpus.qa.audit_fields
python -m tools.corpus.qa.corpus_patrol --mode full
```

Manifest updates write immediately. Markdown and text are rehashed even at the same size. For other same-size changes verify replacements and use `update_manifest --force`. Reconcile per-layer registrations and run the relevant QA profile before handoff.

Use an isolated copy with matching real MeSH data. Preview lists candidates. Apply checks the vocabulary and archive conflicts before moving documents in each layer. Stop on errors and reconcile earlier layers and any partial writes. Never delete older archives to clear conflicts.

For periodic literature refresh check source versions, eligibility, exemptions and quotas first. Preview `python -m tools.corpus.archive.archive_literature`, confirm removals, apply and verify with `--verify`. Reconcile the affected layer and lifecycle. Archive downstream blocks and vectors only for explicitly retired IDs in a separate copy after checking backups. Never use `--drop-live` for an ordinary replacement. Preserve the serving instance until [verification](../../medirag-ingest-to-wiki/references/workflow.en.md) succeeds.
