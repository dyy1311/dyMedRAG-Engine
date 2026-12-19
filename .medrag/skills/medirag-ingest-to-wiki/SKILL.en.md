# Build, refresh or move a MediRAG library

[中文](SKILL.md)

Use an external agent at the project root. Start with a read-only plan. Identify the authorized input, version, target, existing service, disk space, credential **names**, services and budget. Never print credentials. Stop on scope conflicts or failed checks. Keep one writer. Exclude personal profiles, conversations and diagnostics.

| Request | First action |
| --- | --- |
| New library | Follow [one textbook](references/first-book.en.md). Preview `tools.init_library` from matching source. In an initialized workspace start at step 2 of `README.en.md`. |
| Local files or an approved URL | Use the [inbox](../medirag-corpus-pipeline/assets/inbox/README.en.md). Fetch only named sources. Stage [CNXML](references/cnxml.en.md) outside the inbox. |
| Refresh or change a book | Preserve the original service. Check a complete, exclusive copy and separate Qdrant before [revision](references/first-book.en.md#revise-a-book) or [maintenance](references/workflow.en.md). |
| Receive an authorized library | Follow [restore and resume](references/local-install.en.md). Never erase occupied destinations. |
| Wrong headings | Use [Wiki repair](../medirag-wiki-tree-gov/SKILL.en.md) on the named book. |

Register and verify each [source](../medirag-corpus-pipeline/SKILL.en.md). Preserve the real license. Use `license_status: demo` only for a user-designated development item. Confirm permitted outbound data separately. DeepSeek Flash handles initial and exit review and Wiki summaries. Pro handles final review. Check stop files before each call.

Finish [block review](../medirag-chunk-block-pipeline/SKILL.en.md) before indexing. Report unresolved spans, ask for delegation and preserve user edits. Block the affected document until every decision is final, QA passes and `--require-ready` succeeds. Verify both indexes, Wiki, hashes, offsets and source lines before handoff. Report unfinished documents, costs, exceptions and untested layers separately.
