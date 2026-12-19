# Repair a named Wiki tree or refresh offsets

[中文](SKILL.md)

Use when a book has false chapters, numbered lists became headings, or lookup slowed after editing abstracts. For an offset-only change, go directly to [verification](references/workflow.en.md#verify). For a book repair, first verify an exclusive working copy with its own Qdrant. Keep the existing service available.

1. Compare actual unit nodes and the expected source headings for the requested ID. Verify the profile and its source path. Check the [repair procedure](references/workflow.en.md) before any write.
2. Preview and review headings, register changes, repeat block review, check promoted lists and resolve outstanding decisions. Failed QA blocks slicing even if the block file has been sealed.
3. Require `--require-ready` on preview and apply. Replace existing dense points by verified ID with `--replace`, update sparse, regenerate changed trees and verify source links. Never remove live points first.
4. Check [failures](references/failures.en.md) before retrying. Do not change global heading logic to fix a book. Keep legitimate numbered article sections.
