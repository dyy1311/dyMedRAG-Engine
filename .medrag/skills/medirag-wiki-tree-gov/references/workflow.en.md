# Repair one textbook

[中文](workflow.md)

Use a matching full project with corpus, chunk, vector, retrieval and Wiki tools. Set ID to the approved corpus_id. Use an exclusive copy, isolated Qdrant and one writer. Verify every selection and exit code. Do not apply all profiles.

## Diagnose

```bash
python -m tools.wiki.scan_dirty --book "$ID"
python -m tools.corpus.clean.heading_gov --list
python -m tools.wiki.verify_tree --book "$ID"
```

Compare the real unit tree with the simulated ingest tree. Verify exactly one matching result. The initialized `tools/corpus/clean/heading_gov/books.jsonl` starts empty. Confirm its corpus_id and ingest_path match the target and check the book's src in profiles.yaml. Stop on missing configuration, empty output or mismatched paths. Check real H1 chapters against the book. Numbered English headings may be genuine.

## Preview and apply

```bash
python -m tools.corpus.clean.heading_gov --book "$ID"
python -m tools.corpus.clean.heading_gov --book "$ID" --apply
python -m tools.wiki.verify_tree --book "$ID"
```

Preview writes a report. Inspect `corpus/reports/heading_gov_report.json` for the exact book, body start, actions, chapter titles and acceptance before applying. Preserve the backup. A failed book retains its original text. Earlier successful books in a batch can remain changed.

Reconcile the [corpus manifests](../../medirag-corpus-pipeline/references/workflow.en.md#reconcile-and-hand-off) and verify fingerprints. If an automatic registration conflicts, stop and check the original. Follow the L1/L4 [review procedure](../../medirag-chunk-block-pipeline/references/workflow.en.md) for this ID. Check every exit disagreement even on a pass. After review and QA inspect numbered lists.

```bash
python -m tools.chunk.qa.demote_list_headings --corpus "$ID"
python -m tools.chunk.qa.demote_list_headings --corpus "$ID" --apply
```

Only apply confirmed false headings. Check the updated version and evidence. Resample stale draws and redo QA if needed. Ask before delegated decisions, preserve user edits and resolve every blank. Never continue on failed QA. Preview strict slicing.

```bash
python -m tools.vector.build_chunks --corpus "$ID" --require-ready
```

After success follow [single-document replacement](../../medirag-ingest-to-wiki/references/workflow.en.md#review-and-rebuild) including the strict apply, embedding, dense replacement and sparse update. For changed trees use `python -m tools.wiki.build_abstract --corpus "$ID" --apply --force --workers 4` at the abstract step. Verify `disclose --level 1`, scan_dirty and verify_tree against source chapter counts and real titles.

## Verify

After all abstract writes, check the version and preview `python -m tools.vector.archive.archive_vectors --link-hash`. Apply only on success. Let the target service refresh lookup or run `python -m tools.retrieval.offsets` once for immediate CLI delivery. This writes directly. Check actual lookup reads and `python -m tools.wiki.hang --text-id "$TID"` using a real affected ID. Verify chapter, abstract, source lines, both indexes and untouched items before switching.

Never overwrite installed tools or run a point deletion for routine repair.
