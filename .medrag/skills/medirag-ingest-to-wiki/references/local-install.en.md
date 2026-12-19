# Restore an authorized library

[中文](local-install.md)

Use only a recipient-approved, separate instance. Retain the original service. Obtain a delivery list with relative paths, sizes, SHA-256, authorized scope, document IDs, recipe, model and dimensions. Check abstracts, embeddings and drug data separately. Exclude profiles, conversations, credentials, logs and the developer workspace.

Verify corpus_config.yaml, rag_config.yaml, runtime_config.yaml, model dimensions, dictionary and recipe.json. Preserve `vector/text/`, `vector/unit/`, `vector/manifest.jsonl`, `vector/embed/` and `vector/embed_manifest.jsonl`. Obtain required terminology. Leave the sender's lookup database and loading ledgers behind. Raw inputs require [a build](first-book.en.md). A retrieval copy without upstream records cannot support reslicing.

Use a dedicated empty Qdrant at `runtime.providers.vector_store.url`. Reusing delivered embeddings and summaries needs no model keys and permits an empty embedding base URL. Natural-language query embeddings require separate configuration and permission. Check each exit code. Stop on mismatch or occupancy. These checks do not lock the target.

## First restore

In a new target containing only the authorized batch, verify local data, FTS5 support and the remote collection list before writing. Exit 1 means differences or occupancy and 2 indicates an execution or configuration error. Obtain missing fingerprints from the provider. Never recreate evidence on arrival.

```bash
python -m tools.vector.qdrant_patrol --all --mode full --before-restore
python -m tools.vector.build_index --all
python -m tools.vector.build_sparse --all
```

Confirm the exact batch. Apply sparse first, then dense. If both drug datasets A4 and A5 were supplied, check their versions and run the commented safety command before building offsets. Set TID to an actual delivered text_id.

```bash
python -m tools.vector.build_sparse --all --apply
python -m tools.vector.build_index --all --apply
# python -m tools.retrieval.build_l2_safety --apply
python -m tools.retrieval.offsets
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.wiki.catalog
python -m tools.wiki.hang --text-id "$TID"
```

Verify actual dense and sparse hits, titles, abstracts, source lines and lookup reads. A fallback scan can conceal a stale lookup database. Keep the original service active until verification passes.

## Resume exactly one interrupted phase

Stop other writers. Verify unchanged delivery files, paths, endpoint and recipe. Preserve SQLite journals and shared memory files. Never infer progress from `--new-only`. Run one line at a time and stop on nonzero exit.

**Sparse started but incomplete.** With an existing SQLite file and no dense writes, preview the plan. Apply only after checking each document. Partial rows or mismatched text, license or schema require investigation.

```bash
python -m tools.vector.build_sparse --all --resume-sparse
python -m tools.vector.build_sparse --all --resume-sparse --apply
python -m tools.vector.qdrant_patrol --all --mode full --after-sparse
```

After a successful check continue at the dense preview in the next block.

**Only sparse completed.** Require complete sparse records and no dense collections, dense loading ledger or lookup database.

```bash
python -m tools.vector.qdrant_patrol --all --mode full --after-sparse
python -m tools.vector.build_index --all
python -m tools.vector.build_index --all --apply
```

**Dense started.** Use only during initial recovery with a complete sparse store, at least one expected collection and no lookup database. Verify the point counts before applying. Keep the default single process.

```bash
python -m tools.vector.build_index --all --resume-dense
python -m tools.vector.build_index --all --resume-dense --apply
```

Verified entries are complete. `ledger-only` repairs recording and `fill` adds missing data. Stop on unknown collections, conflicts or missing registered points. Never empty the instance. Repeat the preview after an interruption. After dense success complete the same safety, offset, patrol and retrieval checks as first restore.

## Windows target

Use Python 3.12 with FTS5, matching jieba and a dedicated Qdrant. Transfer bytes without changing newlines. Set `$env:PYTHONUTF8 = "1"` before running commands in PowerShell. Replace Bash variables with actual IDs. At the offset step the following PowerShell block also checks a real lookup. Keep `.lookup-lock`. Upstream review was tested on Linux.

```powershell
$env:PYTHONUTF8 = "1"
$env:TID = "REPLACE_WITH_REAL_TEXT_ID"
python -m tools.retrieval.offsets
if ($LASTEXITCODE -ne 0) { throw "Offset build failed" }
@'
import os
import sys
from pathlib import Path
from tools.retrieval import offsets
from tools.vector.scope import read_jsonl

root = Path.cwd()
docs = {row["corpus_id"]: row for row in read_jsonl(root / offsets.MANIFEST)}
hit = offsets.selected(root, docs, [os.environ["TID"]], ancestors=True)
sys.exit(1 if hit is None else 0)
'@ | python -
if ($LASTEXITCODE -ne 0) { throw "Offset lookup failed" }
```
