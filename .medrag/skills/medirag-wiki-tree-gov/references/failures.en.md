# Diagnose Wiki problems

[中文](failures.md)

Stop on any failed command. Keep the original library, evidence and active service intact. Resume only the affected document.

| Symptom | Check |
| --- | --- |
| Empty simulated tree or missing profile | Verify books.jsonl, profiles.yaml, exact ID and source. A successful command with no matching rows proves nothing. |
| Spurious cover, credits or table of contents | Check body_start and the book's promotion rules in the profile. Keep real chapters as H1. |
| Source looks correct but numbered lists remain | Inspect applied blocks. Preview demotion, check hashes and resolve pending decisions before strict slicing. Do not demote valid numbered article headings. |
| QA rejection or changed evidence | Stop. Review all disputes and resample if needed. Failed status blocks slicing. Never edit the manifest to mark it ready. |
| Embedding quota response | Wait and retry that ID with one worker and the same provider. |
| Old point IDs remain | Verify collection and run the same `--replace` preview in the isolated copy. Never run `--drop-live`. |
| Slow lookup after an abstract edit | Check unit hashes and refresh offsets once after the batch. A successful fallback scan does not verify the lookup table. |
| No progress message during summary | Check checkpoints and logs. A write may be reported only after an entire book. Avoid duplicate jobs. |
