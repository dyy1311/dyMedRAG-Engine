# Resume block review

[中文](failures.md)

Exit 1 means a failed check, document or evidence issue. Exit 2 can indicate scope, configuration or lock problems. Stop on either. Read the report and keep the original files. Wait for other writers and keep `chunk/.manifest.lock`.

| Symptom | Action |
| --- | --- |
| Model timeout, unavailable Pro or evaluation error | Verify the endpoint, stop flags and budget. Preserve pending decisions. Resume the affected stage with the same ID and run after checking recorded work. |
| Scope becomes empty | Check the ledger. After application or registration use the named ID. Do not assume QA or exit review ran. |
| Missing or stale ledger, baseline or final fingerprint | Compare the version record, source, blocks and ledgers. Restore matching evidence or repeat from the first invalid stage. Never hand-edit a hash. |
| Failed writeback | Check all selected rows. A rejected batch may have written no pointers. Recheck before repeating. |
| qa_failed or invalid_evidence | Keep failed status. Inspect source and sample scope. Restore evidence or repeat exit review, writeback and QA. Never force ready. |
| Outstanding judgments | [Export and reconcile](workflow.en.md#resolve-outstanding-spans). The legacy `--human-final-decision` writes directly. Avoid it for returned files. |
| Empty slices or false chapters | Check excluded headings, body and table classifications. Follow [named Wiki repair](../../medirag-wiki-tree-gov/SKILL.en.md) for a textbook. |

Preserve archived reports. Use a fresh run after a material change. Resuming a recorded stage is different from regenerating detection, which invalidates later review. Never remove an entire working directory to repair one item.
