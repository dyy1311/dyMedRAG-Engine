# Trace a document and verify a port

[中文](index-and-tests.md)

Follow the same corpus_id through raw, parsed, cleaned, labeled, quality, ingest and archived states. Keep evidence for each imported original. Inline pipeline steps can share artifacts when documented. Preserve before and after digests when headers change.

| Record | Key and purpose |
| --- | --- |
| docs/MANIFEST.json | Current paths, bytes, SHA-256, metadata and maintenance dates |
| Per-layer manifest | One logical row per document ID in each scope. Use files or versions for multiple artifacts. |
| Archive manifest | Document ID and original path, retaining history |
| Sidecars | Specialized indexes and reports derived from source data |
| corpus/lifecycle_index.jsonl | Paths, hashes, tools, timestamps, pointers and active, archived or deleted status |

Book chapters belong to the same work. Check I-18 and Q13 before registering them. Verify that hits retain layer, type, license, status, year and, for literature, primary disease and hit tier. Trace a returned ID back to its original.

## Verify the chain

Recompute SHA-256 from each source. Compare the document ID, license, paths and edition at each boundary. Run full patrol and field audit after registration. A second intake must move zero unchanged files. Do not proceed with rejected inputs or stale paths.
