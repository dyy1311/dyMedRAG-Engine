# 用一篇 Markdown 教材验证建库

[English](first-book.en.md)

从完整的可信源码开始。先在源码根目录安装同版 Python 3.12 依赖。源工程可以有自己的库。新目录必须位于源工程外，父目录已存在，目标目录尚不存在。以下命令逐条执行，出现错误就停。独立建库目录已生成时从第二步开始。

## 第一步 创建独立目录

```bash
# Linux 上使用支持 SQLite FTS5 的 Python 3.12。稀疏预演会在内存试建 FTS5 表，报错时先核对解释器。已有同版独立环境可跳过创建和激活两行。
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m tools.init_library ../my-library
python -m tools.init_library ../my-library --apply
cd ../my-library
```

独立目录只提供建库工具和使用说明。不要从源工程复制原清单、向量目录、个人档案、密钥或旧的标题治理名单。不要在这里执行移植脚本覆盖工具。以下命令都在新目录执行。只使用一个写入进程。

## 第二步 收件与离线验收

首次建库先登记首篇并生成总清单，再运行 `python -m tools.corpus.qa.corpus_patrol --mode full`。清单缺失、为空或结构异常时退出码为 1，查看 `corpus/_patrol_report.json` 的 `checks.manifest_error`。已有库应先停下，核实原件并恢复同版清单，不能用空清单重置。完整巡检也会拦截缺失的文件指纹。

从外部教材开始时，记录版本、许可、原件指纹和预处理范围。当前单篇入口接收 Markdown。原件为 CNXML 时使用[按书目转换](./cnxml.md)，复核段落、术语和图号后回到本步。对照本地收件与抓取时使用两个空工程和独立索引。

示例用一篇全新、无外置图片的 UTF-8 教材。将获准使用的文件放为 `corpus/_inbox/l1/Model.md`，伴生文件为 `Model.meta.json`。模板在 `.medrag/skills/medirag-corpus-pipeline/assets/inbox/`。按真实资料替换示例文件名、学科和元数据。填写标题、来源、四位年份或 unknown、许可、source_type、group、reference_role。示例为 textbook、l1_anatomy。护理或职业教材用 supplementary。开发特批仅对用户指定的资料写 license_status=demo，并如实填写 license。指定直链先在收件箱外运行 `python -m tools.corpus.fetch.fetch_http "$URL" "$STAGE/Model.md" --expected markdown --sha256 "$SHA256"`。URL 用获准且不含凭据的直链，STAGE 用独立暂存目录，SHA256 从可信清单独立取得。下载失败时停下核对来源和版本。成功后检查正文，再使用同一入口。

```bash
python -m tools.corpus.manifest.ingest_inbox --json
```

先核对 accepted 仅有 Model.md，收件号为 L1-TEX-model，目标为 raw/l1_anatomy，moved 为 0。确认许可与特批状态。退出码 0 仍可能有 rejected 和 unclassified，逐项报告。保留原件备份。分发后核对实际移动 1 篇，若结果不符先停下，按项目根目录下的 `.medrag/skills/medirag-corpus-pipeline/assets/inbox/README.md`核对。

```bash
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

确认收件结果后再执行以下命令。

```bash
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --apply
```

核对原件、清洗稿、质检稿和最终篇号。特别检查行末数字、断词、目录后粘连的摘要、连续列表及指图句。图题同行有括号署名和教学句时，对照清洗稿确认署名不入正文、前后教学句没有丢失。短语列表要核对首、中、末项，特别检查后接长段落的末项是否被当成小标题。不能用旧稿的行号。再次运行准备命令时，相同输入只补缺件。换版或登记冲突先核对原件与备份。无需修改 registry_data.py。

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

ID 使用 prepare_textbook 输出的最终篇号。记录 RID，断点续跑使用同一批次号。检查规划里确有这一篇、质检是 1/1、四态指纹正确、许可和主辅一致。未配置模型时在这里停止。此时还不能检索。

## 第三步 区块审核

核对允许送往外部服务的原文范围、费用、环境变量和本目录的 .env。DeepSeek 使用 DEEPSEEK_API_KEY_FOR_MEDIRAG，初审和出门用 Flash，未决终审用 Pro，Wiki 摘要用 Flash。每个模型步骤前检查 ~/.local/state/medirag 下的 no_llm.stop 和 l14_final.stop，任一存在即停。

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

读取 chunk/reports 下本次的 qa 和 integrity 报告。确认 H1 至 H4、样本数量、全部出门分歧和未决数。即使单篇通过仍须核对分歧。只读核对可用 `python -m tools.chunk.qa.qa_chunk --corpus "$ID" --force --exit-summary`，若已复核则追加同版复核文件。按区块 Skill 复核出门，重跑要带同版 --exit-review。未决先报告，询问用户自行裁决或授权代判。用户已填的结果优先。未决、失败和证据失效的篇目暂停，不能直接改 ready。有效终裁后按输出刷新版本再继续。

## 第四步 切片和索引

```bash
python -m tools.vector.build_chunks --corpus "$ID" --require-ready
python -m tools.vector.build_chunks --corpus "$ID" --require-ready --apply
```

同一篇重跑显示 `unchanged` 时，切片和目录仍与上游一致，原 Wiki 摘要及已登记的指纹保留。继续核对下游账本，补齐未完成步骤。若显示 `wrote`，复核变更，按顺序更新嵌入、双索引与 Wiki。失败即停，核对该篇三份文件再继续。

在新目录 runtime_config.yaml 的 runtime.providers 下填自己的 embedding.base_url 和 vector_store.url。前者使用支持 qwen3-vl-embedding 的 DashScope API 根地址，密钥变量 DASHSCOPE_API_KEY_FOR_MEDIRAG。后者使用单独启动的空 Qdrant 实例。先检查目标就绪和集合列表。已有任何集合时停止首装，不能清库或覆盖原库。嵌入将发送正文，摘要将发送章节材料。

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

若中途已有写入，核实本批已完成的台账与目标后，从第一个失败步骤继续，不能再按空实例处理。不要重复提交嵌入或强制重做有效摘要。

## 第五步 交付前检查

```bash
python -m tools.vector.archive.archive_vectors --link-hash
python -m tools.vector.archive.archive_vectors --link-hash --apply
python -m tools.retrieval.offsets
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
```

先按原稿核对章节数。含一个正文一级标题的教材若只生成根节点，先回查分块和标题治理。摘要无变化时重跑保留原目录文件。

从 vector/manifest.jsonl 的 text_path 找出一条实际 text_id，运行 `python -m tools.wiki.hang --text-id "$TID"`，核对标题、摘要、源文件行号和原文。从出门判匹配和有分歧的片段中分别抽查。逐行核对切片的实际 text，注意起止行中间可能有被排除的目录行。以原文独有的词分别查稠密和稀疏索引，核对返回的篇号和文本块。记录运行号、版本、篇数、可检索块、未决、特批、失败和未验收层。只有全部通过才可报告该篇已完成。本流程不会替换原库或启动医疗问答服务。

### 同名教材正文修订

仅适用于已用单文件命令完成登记的 Markdown 教材。使用包含完整原料、登记、清单与双索引的独占副本，核对 Qdrant 地址与原库不同，保留原服务。先在副本运行完整巡检。不要直接改 raw、登记文件或总清单。

在 `corpus/_inbox/l1/` 下新建 `_revision` 目录，放入新版 `Model.md` 和同名 `Model.meta.json`。按真实来源核实伴生信息。篇名、学科、年份、来源、许可和主辅关系须与旧登记一致。受限资料仍须用户明确指定特批，填写真实许可和 `license_status: demo`。许可或来源变化时暂停并重新核实。普通收件不处理这个子目录。

```bash
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --revision
# 核对输出的篇号、许可状态和原件指纹，通过后执行
python -m tools.corpus.manifest.prepare_textbook --raw raw/l1_anatomy/Model.md --revision --apply
python -m tools.corpus.manifest.build_layer_manifests --verify
python -m tools.corpus.qa.audit_fields
python -m tools.corpus.qa.corpus_patrol --mode full
```

命令保留候选文件，按同一篇号更新原件、解析、清洗、质检、最终正文、本地登记、生命周期和总清单。层清单路径与元数据不变。逐条确认退出码。若中断，保留 `corpus/registrations/.pending-revision`、候选文件和副本。核对仍为原候选，按相同命令预演、续跑。指纹不符时停止，核查并恢复已验证的副本，不要删除断点强行继续。

`unchanged` 只说明原件字节相同。仍要核对下游完成情况。复核质检稿与入库正文，正文变动后用最终篇号 `--corpus`、新运行号重跑分块、审核和质检。未决先停。通过后执行严格切片、嵌入、稠密单篇换版（`--replace`）、稀疏更新及 Wiki，核验新旧关键词、原文行号与未改篇。不得直接使用旧审核或 `--new-only`。


**交给问答端。** 独立目录只负责生产。使用保留 stopwords.txt 的全新引擎副本，复制 corpus 和 vector 内容，指向同一独立 Qdrant，并配置嵌入与精排地址。在引擎根验证检索。说明书与术语层为 reserved 时没有说明书安全依据和术语扩写。
