# 06 · Library setup and skills

[中文](../zh/06-library-setup.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

From a fresh engine checkout with the environment from chapter 01, create a sibling directory. Preview leaves no directory. Pick another path if the target exists.

```bash
python -m tools.init_library ../my-library
python -m tools.init_library ../my-library --apply
```

Give the external agent the [four entries](../../.medrag/README.en.md). In ../my-library follow [first book](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.en.md) from step 2. Registration alone cannot answer questions. Read 07–09 and finish step 5 before returning here.

Run these Bash commands only in a **fresh engine that has never held data**. Stop services and check paths and free space. Keep existing libraries and engines out of this operation. Retain the engine’s query stopwords.

```bash
(
  set -eu
  test ! -e corpus
  test ! -e vector/manifest.jsonl
  test ! -e vector/index/v1/sparse.sqlite
  test -s vector/index/v1/stopwords.txt
  test -s ../my-library/vector/manifest.jsonl
  cp -a ../my-library/corpus .
  cp -a ../my-library/vector/. vector/
)
```

Configure credentials, embedding and reranking endpoints and the same Qdrant instance separately in the engine. Match the config, index version and dictionary. Run chapter 10 from the engine. On failure retain the library and retry in another fresh engine copy. Perform updates in the library workspace.

---

[Health records](05-health-records.md) · [Sources and intake](07-source-intake.md)
