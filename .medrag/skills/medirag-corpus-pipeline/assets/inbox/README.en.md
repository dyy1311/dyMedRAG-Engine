# Submit a document

[中文](README.md)

Place regular files in `corpus/_inbox/l1/` through `l6/`. Pair `Model.md` with `Model.meta.json` in the same folder. Use a stem containing at least one ASCII letter or digit. Keep a backup. Start with [ordinary metadata](_TEMPLATE.meta.json) or the [development template](_TEMPLATE.demo.meta.json). Replace all example values. Do not include credentials in URLs.

| Field | What to supply |
| --- | --- |
| license, source_url, year | Actual license under rag_config.yaml, source URL, four-digit year or unknown if genuinely unavailable |
| title, source_type | Actual title and an allowed type such as textbook, clinical_reference, guideline, review, frontier, terminology or drug_label |
| group | A group matching the layer. Missing or invalid classification requires review. |
| reference_role | Check primary or supplementary for textbooks. Use supplementary for nursing or vocational material. |
| exempt | Literature quota exemption only. Quality and licensing checks still apply. |

List installed groups and disease keys.

```bash
python -c 'from tools.corpus.manifest.ingest_inbox import GROUP_PREFIX, DISEASE_ORDER; print(sorted(GROUP_PREFIX)); print(list(DISEASE_ORDER))'
```

L1–L4 use a group such as `l1_anatomy` and land under `raw/`. L5–L6 use a group and spectrum key such as `l5_literature/diabetes` and land under `quality/`. Resolve unsorted documents before continuing.

## Development exception

A user's request for “license: demo” designates an individual development exception. The literal value `"license": "demo"` is rejected. Record both fields.

| Verified facts | license | license_status |
| --- | --- | --- |
| Rights reserved | All Rights Reserved | demo |
| License cannot be established | unknown | demo |
| Ordinary approved license | e.g. CC BY 4.0 | known or omitted at intake |

`license.demo_enabled` defaults to true in corpus_config.yaml. Require explicit designation per item, preserve real terms, source and year and check the exception throughout registration and slicing. Disabling the switch rejects new exceptions and blocks manifest updates and patrol for affected collections. Existing Wiki and indexes remain. Development status grants no transfer, publication or commercial rights. Audit delivery separately and use `commercial` filtering for commercial retrieval.

## Preview and resume

```bash
python -m tools.corpus.manifest.ingest_inbox --json
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

Save the first plan. Verify every file, dest, corpus_id, license_status and rejection reason before the second command. The command acts on the accepted batch. Compare moved with physical files and lifecycle records. Exit 0 can include rejected or unclassified documents. Only verified successes may proceed. Use the final registration ID downstream.

Use a single writer and one local filesystem supporting hard links. Avoid symlinks. Case and punctuation can normalize to the same ID. Stop on collisions or orphan sidecars. After interruption keep both copies unchanged because they may share an inode. Recheck destination, sidecar, original digest and lifecycle, then preview again and apply only matching work. Never pair a leftover sidecar with a new file.
