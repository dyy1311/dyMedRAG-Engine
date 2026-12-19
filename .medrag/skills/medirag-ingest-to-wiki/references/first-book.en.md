# Verify a library with one Markdown textbook

[中文](first-book.md)

Use Linux Bash, Python 3.12 with SQLite FTS5 and one writer. Run commands one at a time. Check each result before continuing. If you opened this guide inside an initialized library, start at step 2.

## 1. Create a separate workspace

From a trusted, matching source checkout, choose a new sibling path whose parent exists. The source may have its own library. Skip environment creation and activation if the matching environment is active.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m tools.init_library ../my-library
python -m tools.init_library ../my-library --apply
cd ../my-library
```

Keep the environment active. From now on work in the new directory. Use its tools. Leave the original manifests, private keys, profiles, vectors and heading rules behind.

## 2. Register and verify input offline

For a fresh library, register the first document **before** full patrol. For an existing library, patrol first. A missing, empty or malformed manifest stops patrol with exit 1. Inspect `checks.manifest_error` in `corpus/_patrol_report.json`. Recover the matching manifest from backup. Never reset an existing library with an empty manifest.

Record version, attribution, rights, original digest and preprocessing. For [CNXML](./cnxml.en.md), convert and check paragraphs, terms and figure references first. To compare local and fetched inputs, use separate workspaces and indexes.

Use one authorized UTF-8 Markdown file without external images. For an approved direct download, supply a credential-free URL, separate staging directory and independently trusted SHA-256. Run `python -m tools.corpus.fetch.fetch_http "$URL" "$STAGE/Model.md" --expected markdown --sha256 "$SHA256"`. Stop on failure. Inspect the actual text and keep a backup. Skip the download for a local file.

Place `Model.md` and `Model.meta.json` in `corpus/_inbox/l1/`. Follow `.medrag/skills/medirag-corpus-pipeline/assets/inbox/README.en.md`. Replace example metadata with the real title, source_url, year, license, source_type, group and reference_role. This example uses `textbook` and `l1_anatomy`. Nursing or vocational materials are supplementary. Only for a user-designated development exception, set `license_status` to `demo` alongside the actual license.

```bash
python -m tools.corpus.manifest.ingest_inbox --json
```

Expect just Model.md in accepted, intake ID `L1-TEX-model`, destination `raw/l1_anatomy` and moved count 0. Report rejected and unclassified entries even on exit 0. Verify licenses, exceptions and the entire planned batch before writing.

```bash
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

Check that exactly one file moved. Pause on discrepancies. Preview and then prepare the document.

```bash
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --apply
```

Check raw, parsed, cleaned, quality and ingest text. Compare line-end numbers, broken words, headings, consecutive list items, figure references and text beside credits. Confirm that teaching sentences survive and attribution stays out of the body. Use current line numbers. Identical input can resume missing work. Stop on registration conflicts. No source code edits are needed.

```bash
python -m tools.corpus.manifest.update_manifest
python -m tools.corpus.manifest.build_layer_manifests
python -m tools.corpus.manifest.build_layer_manifests --verify
python -m tools.corpus.manifest.build_lifecycle_index
python -m tools.corpus.qa.audit_fields
python -m tools.corpus.qa.corpus_patrol --mode full
python -m tools.corpus.qa.qa_corpus --dir corpus/quality/l1_anatomy --profile textbook --manifest docs/MANIFEST.json --jobs 1 --out corpus/_qa_report.json
ID=L1-TEX-model_md
RID=$(date +%Y%m%d-%H%M%S)
python -m tools.chunk.segment.detect_blocks --corpus "$ID"
```

Use the final ID from `prepare_textbook`. Save RID for resuming this review. Verify 1/1 QA, fingerprints, license, reference role and the exact planned scope. **Stop here without authorized model access.** The document is not yet searchable.

## 3. Review blocks

Verify outbound permission, charges and local environment variables, which take precedence over the workspace `.env`. DeepSeek uses `DEEPSEEK_API_KEY_FOR_MEDIRAG`. Use Flash for initial and exit review, Pro for outstanding final review and Flash for Wiki. Stop before each model step if either `no_llm.stop` or `l14_final.stop` exists under `~/.local/state/medirag/`.

```bash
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

Inspect the current QA and integrity reports in `chunk/reports/`, H1–H4, sample sizes, every exit disagreement and unresolved counts. For a read-only summary use `python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-summary`. Include the same `--exit-review` file on reruns if reviewed. Follow `.medrag/skills/medirag-chunk-block-pipeline/references/workflow.en.md`. Stop on failed QA or stale evidence. Ask whether to resolve remaining blanks on the user's behalf. Preserve user decisions and wait without authorization. Refresh hashes after final decisions. Never set ready by hand.

## 4. Slice and index

```bash
python -m tools.vector.build_chunks --corpus "$ID" --require-ready
python -m tools.vector.build_chunks --corpus "$ID" --require-ready --apply
```

If unchanged, keep existing abstracts and registered hashes. Resume missing downstream stages. If written, inspect the changes and update embeddings, both indexes and Wiki in order. Inspect the text, unit and manifest files after failure.

In `runtime_config.yaml` under `runtime.providers` set `embedding.base_url` to the DashScope API root for `qwen3-vl-embedding` and `vector_store.url` to your dedicated empty Qdrant instance. Use `DASHSCOPE_API_KEY_FOR_MEDIRAG`. Embeddings send text and abstracts send chapter material. Check readiness and collections before first write. **Stop if any collection exists.**

```bash
python -c 'from tools.vector.store import QdrantHttp; q=QdrantHttp(); q.health(); raise SystemExit(1 if q.list_collection_names() else 0)'
python -m tools.vector.build_embed --corpus "$ID" --workers 2
python -m tools.vector.build_embed --corpus "$ID" --workers 2 --apply
python -m tools.vector.build_index --corpus "$ID"
python -m tools.vector.build_index --corpus "$ID" --apply
python -m tools.vector.build_sparse --corpus "$ID"
python -m tools.vector.build_sparse --corpus "$ID" --apply
python -m tools.wiki.build_abstract --corpus "$ID" --workers 4 --apply
python -m tools.wiki.disclose --corpus "$ID" --level 1
python -m tools.wiki.scan_dirty --book "$ID"
```

After a partial write, verify the target and ledgers for this batch and resume at the first incomplete step. Avoid paying again for valid embeddings or summaries.

## 5. Verify before handoff

```bash
python -m tools.vector.archive.archive_vectors --link-hash
python -m tools.vector.archive.archive_vectors --link-hash --apply
python -m tools.retrieval.offsets
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
```

Compare chapters against the source. If an H1 in the body produced only a root node, check blocks and headings. Choose an actual text_id from the document at text_path in `vector/manifest.jsonl`. Run `python -m tools.wiki.hang --text-id "$TID"`. Verify title, abstract, source lines and actual text. Inspect matches and disagreements. Excluded lines may fall between the start and end of a slice.

Test dense and sparse retrieval separately using a distinctive source term. Verify the IDs and passages. Record versions, run IDs, counts, searchable blocks, unresolved decisions, exceptions, failures and untested layers. Report completion only after all checks pass. Keep the existing service unchanged.

## Revise a book

Use only for a registered single-file Markdown textbook. Work in a verified exclusive copy with all source files, registrations, ledgers, both indexes and a distinct Qdrant endpoint. Patrol first. Keep the existing library serving.

Put the revised Model.md and Model.meta.json in `corpus/_inbox/l1/_revision/`. Preserve identity, group, year, source, license and role. Confirm the same development exception if relevant. Stop if rights or origin changed. Check the proposed ID, license and digest before applying.

```bash
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --revision
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --revision --apply
python -m tools.corpus.manifest.build_layer_manifests --verify
python -m tools.corpus.qa.audit_fields
python -m tools.corpus.qa.corpus_patrol --mode full
```

Keep the candidate and `corpus/registrations/.pending-revision` after interruption. Preview the same candidate and resume. On digest mismatch recover a verified copy. Never delete the checkpoint to force progress.

An unchanged result describes source bytes only. Check downstream work. For changed text, use the final ID with `--corpus` and a fresh RID. Repeat block review and QA. After resolution and strict slicing, update embeddings, [replace the registered dense document](./workflow.en.md), then refresh sparse and Wiki. Test new and removed terms, source lines and unaffected documents. Never reuse stale reviews or select a revision with `--new-only`.


**Query handoff.** Keep the prepared library separate. Use a fresh engine with its own stopwords.txt. Copy corpus and vector contents into it and point it at this Qdrant. Set both embedding and rerank endpoints there. Test retrieval at the engine root. With label and terminology layers reserved, no safety evidence or glossary expansion is available.
