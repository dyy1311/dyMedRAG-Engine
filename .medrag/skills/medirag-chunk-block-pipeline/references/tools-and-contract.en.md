# Tools, scope and records

[中文](tools-and-contract.md)

Run Linux Python 3.12 with the matching dependencies and `tools/corpus`, `corpus_config.yaml`, `rag_config.yaml`, `runtime_config.yaml`, `docs/MANIFEST.json`, layer manifests and ingest material. Keep existing tools and local configuration. Review needs `DEEPSEEK_API_KEY_FOR_MEDIRAG`. Never put secrets on the command line.

| Layer | Tool path | Limits |
| --- | --- | --- |
| L1/L4 | tools.chunk.segment, qa and manifest | Exclude independently indexed l4_statpearls, L2 labels and L3 terminology |
| L5/L6 | tools.chunk.L5_6 | Separate literature rules and sampling. Keep the package spelling. |

Pick a single scope such as `--corpus`, `--group`, `--new-only`, `--changed-only` or explicitly approved `--all` where supported. Confirm the dry plan. Use `--force` only when a ready, unchanged item needs intentional review. Configure paths, exclusions, sampling, limits, archive retention and manifest locks in chunk_config.yaml.

## Integrity

- A11 rows identify source line ranges and content type. Check complete line coverage, including blanks, and retain provenance for reclassifications.
- A13 at `chunk/manifest.jsonl` stores corpus_id, layer, source type, input and block paths, counts, hashes, four ledger pointers, status and blocked_reason. One row per document. Pending and failed items must stop.
- `input_sha256` binds the ingest bytes. `blocks_sha256` binds the baseline used for initial and final review. `a11_sha256` binds the applied version used for exit review. Retain even empty ledgers and the adjacent version history.
- Check H1–H4 across layer identity and paths, source hashes, type counts, final file and ledger digests, and the one-to-one mapping of A11 to A13.

## Final block types

Use one of `body`, `table`, `cover`, `copyright`, `toc`, `heading`, `preface`, `acknowledgements`, `contributors`, `index`, `appendix`, `references`, `exercise`, `navigation`, `boilerplate`, `blank`, `off_topic` or `back_matter`. Never return `unknown_need_review` or `need_human` as final. Use table only for HTML tables. Only body and table feed retrieval. Confirm the source lines, nearby context and span shape. Keep numbered clinical lists as body and figure captions as boilerplate. See [returning decisions](workflow.en.md#resolve-outstanding-spans).
