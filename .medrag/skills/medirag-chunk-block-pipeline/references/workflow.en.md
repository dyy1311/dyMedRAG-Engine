# Review a registered document

[中文](workflow.md)

Set ID to the final corpus_id and RID to a unique run ID. Work at the project root. Confirm the [layer](tools-and-contract.en.md), data permissions, cost, model slots and stop files before each model step. Check each command separately. On failure stop and read [recovery](failures.en.md). Keep a record of the plan. The two layer paths share a manifest and must run serially.

## L1 and L4

```bash
python -m tools.chunk.segment.detect_blocks --corpus "$ID"
python -m tools.chunk.segment.detect_blocks --corpus "$ID" --apply
python -m tools.chunk.qa.review_body --stage review_unknown --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_body --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_final --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage apply --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.qa.review_body --stage review_guard --corpus "$ID" --run-id "$RID" --apply
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID"
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID" --apply
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --run-id "$RID" --apply
```

Use the same RID within the review. A fresh baseline requires every subsequent stage. For an existing book use an isolated copy. For approved full review preview the exact scope first. Do not force an entire batch to fix one document. For changed material avoid stale `--new-only` selections. After heading governance check [numbered lists](../../medirag-wiki-tree-gov/references/workflow.en.md) before slicing.

## L5 and L6

Use the literature modules. Confirm scope before writing. Use `--ledger` on application and on QA writeback. Check that the expected ledgers were recorded. After registration continue by explicit ID.

```bash
python -m tools.chunk.L5_6.scope_L5_L6 --corpus "$ID"
python -m tools.chunk.L5_6.detect_blocks_L5_L6 --corpus "$ID"
python -m tools.chunk.L5_6.detect_blocks_L5_L6 --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_unknown --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_body --corpus "$ID" --apply
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_final --corpus "$ID" --apply
python -m tools.chunk.L5_6.apply_L5_L6 --corpus "$ID" --apply --ledger
python -m tools.chunk.L5_6.review_body_L5_L6 --stage review_guard --corpus "$ID" --apply
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID"
python -m tools.chunk.manifest.writeback_manifest --corpus "$ID" --apply
python -m tools.chunk.L5_6.qa_L5_L6 --corpus "$ID" --run-id "$RID" --force --apply --ledger
```

Check Q11, Q14, coverage and all four ledger hashes. The 5% literature threshold is a layer report. For a layer-level claim inspect the entire corresponding sample, including both groups. Use `python -m tools.chunk.L5_6.qa_L5_L6 --all --force --exit-summary` without apply or ledger for a read-only summary. Report missing groups or invalid evidence.

## Review exit disagreements

Read `chunk/reports/qa_<RID>.json` and the integrity report. Inspect `run.per_work[].exit`. For L1/L4 sample up to eight body and eight other blocks per document, excluding blanks and unresolved spans. The denominator is actual draws. At most 10% may disagree, so 1/16 passes and 1/8 fails. Check **all** disagreements, including those below the limit. A changed draw or invalid evidence needs version checks and, where required, new sampling, writeback and QA.

For L1/L4 save a local UTF-8 JSONL file covering all and only disputed rows of the named document. Each row needs `corpus_id`, the draw's `ledger_sha256`, a [final type](tools-and-contract.en.md#final-block-types) in `expected_type` and a `reason` of 1–300 characters without source text. Retain the original type if correct. Set FILE to that file and NEW_RID to a fresh report ID.

```bash
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-review "$FILE"
python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-review "$FILE" --run-id "$NEW_RID" --apply
```

Preview first. Stop on invalid files. A valid rejection may be recorded by full QA. One confirmed erroneous inclusion or exclusion of body or table blocks the document. Other remaining errors use the original denominator. This review preserves the original sample and Q16. On rerun supply the same valid review explicitly. To correct the text rerun affected stages.

## Resolve outstanding spans

Report the document ID, QA run ID, reason, total, filled and blank counts and paused steps. Ask “May I decide the remaining blank spans as final decisions, or would you like to return some or all decisions yourself?” Respect prior authorization for the same scope. Silence leaves the document paused.

```bash
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --export review.jsonl
```

Use the QA run that produced the current table. Share exported source only as authorized. Ask the user to inspect source_path and nearby lines, fill only `final_human_decision` using the [allowed types](tools-and-contract.en.md#final-block-types), preserve all rows and fields, and return the complete UTF-8 user.jsonl or its local path with ID and RID. Leave uncertain rows blank.

After authorization fill only outstanding blanks in a separate agent.jsonl copy using the source, context and final-review rationale. Keep human edits. Ask the user to resolve conflicting human decisions. Agent decisions are final. Omit the absent option for human-only or delegated-only review.

```bash
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --user user.jsonl --agent agent.jsonl
python -m tools.chunk.qa.finalize --run-id "$RID" --corpus "$ID" --user user.jsonl --agent agent.jsonl --apply
```

Apply only after preview exits 0. Exit 1 means blanks remain and 2 indicates a conflict or invalid input. Keep partial files. Re-export after a QA version change. Run the emitted `tools.chunk.qa.hashchain` command with the pre-write digest. Confirm zero pending decisions. Finalization preserves failed QA status. With QA passed and all hashes verified, preview `python -m tools.vector.build_chunks --corpus "$ID" --require-ready` before adding `--apply`. Keep other unresolved documents out of slicing, embedding, indexing and Wiki.
