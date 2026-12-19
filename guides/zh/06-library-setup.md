# 06 · 空库与建库技能

[English](../en/06-library-setup.md) · [目录](README.md) · [MediRAG](../../README.md)

从全新引擎根创建同级独立目录。保持第 01 章环境。预演不创建目录，目标已存在须换路径。

```bash
python -m tools.init_library ../my-library
python -m tools.init_library ../my-library --apply
```

让外部 Agent 读取[四个入口](../../.medrag/README.md)。在 ../my-library 按[首篇教材](../../.medrag/skills/medirag-ingest-to-wiki/references/first-book.md)第二步开始。仅登记不能问答。先阅读 07–09，完成第五步后再回此处。

只在**从未装库的全新引擎副本**执行下列 Bash 命令。先停服务，核对目录和磁盘空间。原库、已用引擎与旧索引不要参与。保留引擎自带的查询停用词。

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

在引擎单独配置凭据、嵌入与精排地址、同一 Qdrant 实例。两端配置、索引版本与词典须匹配。在引擎执行第 10 章命令。遇错误保留建库目录，用另一全新副本重试。更新仍在独立建库目录完成。

---

[健康档案](05-health-records.md) · [来源与收件](07-source-intake.md)
