# Maintain an existing library

[中文](workflow.md)

For new targets follow [first book](first-book.en.md) or [restore](local-install.en.md). From the project root, verify the allowed sources, outbound scope, target paths, free space and active writers. Isolate both the workspace and Qdrant before modifying an existing library. Keep the original service available. Abort on a failed command and investigate its report.

## Inspect before changes

```bash
python -m tools.corpus.qa.corpus_patrol --mode full
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
```

Check current fingerprints and records. Distinguish a scheduled refresh reminder from a hash mismatch. Correct missing or inconsistent evidence before writing. Plan only the named documents. Check [intake](../../medirag-corpus-pipeline/references/workflow.en.md), [revision](first-book.en.md#revise-a-book) or [heading repair](../../medirag-wiki-tree-gov/references/workflow.en.md) as appropriate.

## Review and rebuild

Follow [block review](../../medirag-chunk-block-pipeline/references/workflow.en.md). Check `no_llm.stop` and `l14_final.stop` under `~/.local/state/medirag/` before each model step. Verify `llm` and `llm_wiki` use DeepSeek Flash, `llm_final` uses DeepSeek V4 Pro. Keep unresolved decisions pending if Pro is unavailable. Preserve user edits and resolve blanks only with authorization.

Set ID to the registered document. For **existing dense points** in the same verified collection use the sequence below. For an entirely new document use [first book step 4](first-book.en.md#4-slice-and-index) with normal insertion. An empty-instance check applies only to first installation. Never drop old points first. Never retry a failed replacement as an insertion.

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

Preview verifies local material. Replacement writes and reads back new points before removing obsolete ones. After interruption verify the endpoint and hashes and repeat the same replacement. Stop on collection or ownership conflicts. On embedding 429 wait and retry with one worker on DashScope `qwen3-vl-embedding`. When heading or unit structure changed, add `--force` to the abstract command. Valid checkpoints can still be reused. A model change alone may reuse existing summaries. Check provenance and costs before moving checkpoints.

For L5/L6, build abstracts even after slicing. The catalog groups by spectrum. Follow `disclose --unit-id` to the document and sections. A numbered article section can be legitimate.

## Verify the whole batch

After the last Wiki write follow [step 5](first-book.en.md#5-verify-before-handoff) including `--link-hash` and patrols. The service normally refreshes lookup.sqlite on startup and periodically. For CLI-only delivery, disabled refresh or immediate verification, run `python -m tools.retrieval.offsets` once on the target after writes settle. It writes directly. Verify actual offset reads, retrieval, source lines and untouched documents before switching. Roll back by retaining the prior service.

An A4 drug lookup change needs offset refresh. An A5 safety change needs `python -m tools.retrieval.build_l2_safety --apply`. Do both for a combined update. Merely reviewing blocks requires neither.
