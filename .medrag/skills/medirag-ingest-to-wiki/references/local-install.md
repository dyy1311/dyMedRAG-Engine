# 小范围授权知识库装载

[English](local-install.en.md)

接收方在本地工程中将下方指令交给自己的外部 Agent（例如 Codex）。无需打开 MediRAG 问答页，内置医疗 Agent 不参与装载。下列步骤复用仓库现有命令。独立安装器、分发包格式和自动切换尚未实现。不能直接把开发目录当成交付包。

> 使用 medirag-ingest-to-wiki，从［已授权的本地资料目录］装载到［新的独立实例］。核对交付清单和版本，仅操作这一实例。复用已有嵌入与 Wiki，恢复本地检索并验收。有缺件或冲突就停下，不覆盖使用中的库。

## Windows 目标机

Linux 到原生 Windows 的单篇恢复已验证。使用 Python 3.12、同版 jieba、支持 FTS5 的 SQLite 和独立空 Qdrant。PowerShell 先设置 `$env:PYTHONUTF8 = "1"`，按字节复制文件，保留原换行和指纹。只装载已有向量和 Wiki 时无需配置模型凭据。目标重建定位库后要检查实际定位读取，普通检索成功也可能走了原文扫描。

从目标工程根目录运行下面的检查。将 TID 替换为交付清单中实际切片对应的 text_id。定位未命中时检查目标文件和版本，停止切换服务。

```powershell
$env:PYTHONUTF8 = "1"
$env:TID = "填入实际的 text_id"
python -m tools.retrieval.offsets
if ($LASTEXITCODE -ne 0) { throw "定位库重建失败" }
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
if ($LASTEXITCODE -ne 0) { throw "定位未命中" }
```

本次只覆盖目标机装载。上游区块管线仍用 Linux。手动重建会等待其它重建进程释放锁，后台遇忙会留到下一轮。请保留 .lookup-lock。

## 先核对接收条件

- 提供方列出允许交付的篇号、适用范围、文件相对路径、大小和 SHA-256、索引版本、嵌入模型与维度。目录、摘要、嵌入和药品数据同样按范围核对。没有交付依据的文件不复制。排除个人档案、会话、日志、密钥和整个开发工作区。
- 仅在接收方指定的独立实例中操作。检查本机 `corpus_config.yaml` 的疾病谱、`rag_config.yaml` 的索引配方、`runtime_config.yaml` 的模型与维度。缺少 corpus 配置时，L5/L6 稠密灌库预演也不能解析集合名。核对向量服务指向独立的空 Qdrant 实例，不能只换工程目录。已有同版本集合、现役服务仍在写、交付清单缺失、文件损坏或版本不兼容时停止。禁止为腾位置删除现有库。
- 在新实例中按交付清单保留相对目录。正文与目录用 `vector/text/`、`vector/unit/` 及其 `vector/manifest.jsonl`。复用嵌入需要 `vector/embed/`、`vector/embed_manifest.jsonl` 和配套的索引配方与词典。检查每个篇号的文件、哈希、条数和层级。接收方另备实际需要的术语表。仅有一堆原始文件时改走[自行建库](first-book.md)。
- 不将来源机器的 `lookup.sqlite`、稠密和稀疏灌库记录当成目标机已装载的凭据。没有维护用原件和上游账本的副本只能作为检索交付，不能宣称可重切或重建来源链。

使用 `tools.init_library` 新目录时，先在 `runtime_config.yaml` 中配置 `runtime.providers.vector_store.url` 指向独立空 Qdrant。只复用已有向量时，`runtime.providers.embedding.base_url` 可留空，无需模型密钥。保留模型名和维度，核对配方、词典与已登记版本。不要填占位地址。验收稠密命中可用已交付向量。需要从自然语言生成查询向量或为正文重新嵌入时，另行核准并配置模型地址和凭据。

## 在空实例恢复

以下针对已经核准、按原路径放置的整批切片和嵌入。使用目标工程自己的 Python 环境，逐条确认退出码。此处 `--all` 只覆盖新实例内交付清单的篇号。

```bash
python -m tools.vector.qdrant_patrol --all --mode full --before-restore
python -m tools.vector.build_index --all
python -m tools.vector.build_sparse --all
```

装载前检查、稀疏预演和写入都会用当前 Python 在内存试建 FTS5 表。若退出码为 2 并提示 FTS5，核对报错中的解释器路径、SQLite 支持及权限，修复环境后重新预检。

第一条命令用于首次装载。它要求目标版本的 `recipe.json` 与配置一致，切片与嵌入清单有相同的非空篇号集合，正文、目录和嵌入均有可核对的文件指纹。由提供方在交付前核对版本并完成 `--link-hash`，接收方遇到缺指纹的旧账应先联系提供方复核。不要在接收端按现有文件补造依据。

检查复用嵌入 full 巡检，确认目标版本没有灌库账本、稀疏库和定位库，再访问目标 Qdrant 的就绪和集合列表。目标实例需无集合。退出码 1 表示发现差异或占用，2 表示参数、读取、配置或连接错误。任何非零结果都停止。检查不调用模型，不写库，也不锁住目标。它无法代替提供方交付清单或许可审核。后两条仍要执行，验证实际入库路径。

确认范围与配方后才写入。只用已交付的嵌入，无需重新请求嵌入模型。包含说明书时另核对 A4、A5 的版次，再投影安全段。

```bash
python -m tools.vector.build_sparse --all --apply
python -m tools.vector.build_index --all --apply
# 仅提供 A4、A5 时执行
# python -m tools.retrieval.build_l2_safety --apply
python -m tools.retrieval.offsets
python -m tools.vector.embed_patrol --all --mode full
python -m tools.vector.sparse_patrol --all --mode full
python -m tools.vector.qdrant_patrol --all --mode full
python -m tools.wiki.catalog
python -m tools.wiki.hang --text-id "$TID"
```

`TID` 取交付清单中真实正文的 text_id。核对所属篇、目录顺序、摘要、双库命中及来源。含说明书时再按已知版次抽查安全段。报告通过的层、缺失项、目标库地址和验收结果，不把正文贴进日志。

## 稀疏装载中断后续跑

仅用于把已有切片和嵌入首次装入独立目标。先停止其它写入，确认目标目录、交付清单和 Qdrant 地址，保留原服务。使用独立索引目录，不能链接到其它目录。目标已有 `sparse.sqlite`，尚无定位库、稠密账本或远端集合。若连稀疏库也未创建，回到 `--before-restore` 检查。已上线的库和单篇换版另走更新流程。

```bash
python -m tools.vector.build_sparse --all --resume-sparse
# 逐篇核对计划，退出码为 0 且目标不变时再应用
python -m tools.vector.build_sparse --all --resume-sparse --apply
# 成功后先检查稀疏库，再继续稠密装载
python -m tools.vector.qdrant_patrol --all --mode full --after-sparse
```

预演在本机私有临时目录复制数据库和同名回滚日志，由 SQLite 尝试恢复。它会重新分词并核对全库，在临时目录暂存待补行，需预留相应磁盘空间。原库、日志和账本保持不变。通过本地检查后只读访问目标 Qdrant，不请求模型。

| 输出 | 核对结果 | 应用动作 |
| --- | --- | --- |
| `verified` | 索引行与登记均一致 | 跳过 |
| `ledger-only` | 已提交完整一篇，尚未登记 | 只补登记 |
| `fill` | 整篇未写且未登记 | 事务内插入并回读，提交后登记 |

应用会重做预检，允许 SQLite 恢复原库。检查不锁定实例。遇到部分缺行、许可或正文不符、陌生表、异常日志或任何非零退出码，停止并保留现场。不要手动删除日志，也不要用 `--new-only` 猜测进度。再次中断从预演开始。通过 `--after-sparse` 后继续稠密预演和写入，再重建定位库并核对检索和原文。

## 仅写完稀疏库时继续

停止其它写入，确认目标目录与服务都是本次的独立实例，核对原交付清单。只有稀疏写入完整成功、稠密还未写入时使用下列命令。逐条确认退出码，不与 `--before-restore` 同用。

```bash
python -m tools.vector.qdrant_patrol --all --mode full --after-sparse
python -m tools.vector.build_index --all
python -m tools.vector.build_index --all --apply
```

第一条只读检查再次核对切片、Wiki、嵌入，要求稀疏账篇号集合、正文指纹、配方和完整稀疏巡检通过，定位库、稠密账及远端集合都不存在。检查不锁定实例，预演和写入之间不要换配置或并发写入。若有 SQLite 日志或共享内存文件，先停止写入并核实数据库状态，保留现场，不能直接删除辅助文件。任何非零结果都停止。稠密写入已开始时按下节处理，状态不明先保留原实例并核实。

稠密写入成功后按首次装载步骤重建定位库。含说明书时先按版次投影安全段。完成三项巡检与检索、挂链验收后再切换。

## 稠密装载中断后续跑

仅用于首次装载到独立目标的中断恢复。先确认目标地址、交付清单和已写范围，停止其它写入，保留原服务。稀疏库须已完整写入，目标 Qdrant 至少已建一个预期集合，尚未重建定位库。远端无集合时先核对是否连错服务，确认尚未开始写稠密库再用 `--after-sparse`。已有定位库、已投入使用的服务或单篇换版不适用。

本次预演会连接目标 Qdrant 读取集合、点和向量，不写库、不请求模型。指定 `--all`，保持默认单进程。不要用 `--new-only` 推断中断位置，未记账的点也可能已经写入。

```bash
python -m tools.vector.build_index --all --resume-dense
# 核对篇号、已写点数和待补点数。确认目标实例和文件未变后再执行
python -m tools.vector.build_index --all --resume-dense --apply
```

`verified` 表示登记和实际点都核对通过，`ledger-only` 表示只需补记，`fill` 表示待补点。若出现 `incomplete-index`，只有尚无点且字段类型一致的集合才能补齐缺失的字段索引。以最终退出码为准，逐篇输出不能代表整批通过。

应用时重新核对本地文件、稀疏库、稠密登记和远端全部点。只补缺失点，每批写前再查点号占用，每篇回读无误后才记账。遇到陌生集合、错篇、冲突点或已登记却缺点，立即停止。保留现场核实版本和服务，不要清空或直接全量覆盖。检查不持有写锁。再次中断仍从预演开始。

成功后按首次装载步骤重建定位库，核验嵌入、稀疏和稠密巡检，回查 Wiki 和原文，再决定是否切换。
