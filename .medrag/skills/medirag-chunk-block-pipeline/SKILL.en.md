# Review corpus blocks before slicing

[中文](SKILL.md)

Use for L1/L4 books and guidelines or L5/L6 literature already registered in a MediRAG corpus. Read `corpus/ingest` and write block files (A11), review ledgers, version records, the block manifest (A13) and QA reports. Leave source text and corpus ledgers unchanged. Embedding, indexing and summaries belong to the [next stage](../medirag-ingest-to-wiki/SKILL.en.md).

1. Verify the [installed tools, layer and scope](references/tools-and-contract.en.md). Work in an exclusive copy for refreshes. Preview one named ID before applying. Use one writer across both pipelines.
2. Run the [workflow](references/workflow.en.md) through detection, initial review, final review, application, exit review, manifest writeback and QA. Use DeepSeek Flash for initial and exit review and DeepSeek V4 Pro for final review. Confirm outbound scope, credentials and cost. Stop if `~/.local/state/medirag/no_llm.stop` or `~/.local/state/medirag/l14_final.stop` exists.
3. Review every exit disagreement. For `need_human` state the reason, ID, run and counts. Ask whether the user will decide or authorizes the agent to fill blanks as final decisions. Keep existing human decisions. Pause the affected document until complete.
4. Follow [failure recovery](references/failures.en.md) for missing evidence, stale hashes or failed QA. Require verified fingerprints, ready status, no blocker, no unresolved blocks and a successful `--require-ready` preview before handing off.
