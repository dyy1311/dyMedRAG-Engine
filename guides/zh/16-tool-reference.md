# 16 · 工具与命令

[English](../en/16-tool-reference.md) · [目录](README.md) · [MediRAG](../../README.md)

## 命令行

从工程根运行 python -m tools.模块 --help。按首篇顺序逐条核对参数。预演后核对目标才加 --apply。清单生成、定位库和用户服务可直接写入。回退使用完整旧副本。

| tools.* | 前提与作用 |
| --- | --- |
| init_library TARGET | 源码 → 预演或创建独立目录 |
| corpus.manifest.ingest_inbox --json | 伴生文件 → 收件计划或移动 |
| corpus.manifest.prepare_textbook --raw PATH | 原件 → 分阶段登记，--revision 换版 |
| corpus.manifest.update_manifest / build_layer_manifests / build_lifecycle_index | 登记 → 写总清单、层账、生命周期 |
| corpus.qa.corpus_patrol --mode full / audit_fields / qa_corpus | 读取已登记文件，写巡检和质检报告 |
| chunk.segment.detect_blocks / chunk.qa.review_body | 准入稿 → 区块和付费审核 |
| chunk.manifest.writeback_manifest / chunk.qa.qa_chunk | 审核 → 回写状态、核验指纹 |
| chunk.qa.finalize / chunk.qa.hashchain | 授权裁决与版次刷新 |
| vector.build_chunks --require-ready / build_embed | 已通过审核 → 切片、付费嵌入 |
| vector.build_index / build_sparse | 嵌入与正文 → 双索引 |
| wiki.build_abstract / disclose / hang | 摘要计费并回写，后两者查目录 |
| retrieval.offsets / build_l2_safety | 更新定位或说明书投影 |
| retrieval.probe --all --query QUERY | 在就绪引擎查资料，可能计费 |
| frontend.server / frontend.login_shell | 启动本机进程，运行期写用户数据 |

## 会话工具

| 动作 | 参数，星号必填 | 用途与边界 |
| --- | --- | --- |
| cache_query | — | 把本句原文记入会话窗口，随后由主 agent 问还要不要补充。 |
| execute(direct) | — | 用窗口里已有的原文做直接回答。 |
| execute(chain) | — | 用窗口里已有的原文跑复杂医学思考链。 |
| read_ledger | dialog_id (integer), keywords (string) | 回看用户原话、获准回答和成功动作。提案生成不等于已提交。可按词找句子。不改已有笔，不查库。 |
| read_portrait | — | 回看本会话个人画像。返回槽名、是否有值和当前正文。 |
| read_recall | — | 回看本会话已经收下的召回。不发起新检索。 |
| host_archive_change | — | 宿主按间隔对照个人画像和固定健康档案。模型不要选。 |
| model_archive_change | points (string) | 把这一句要记的事实做成档案确认条目。当轮原句由宿主附上。 |
| archive_write | — | 把用户勾选的档案条目写入固定档案。 |

## 医学分析工具

| 动作 | 参数，星号必填 | 用途与边界 |
| --- | --- | --- |
| wiki_catalog | corpus_id (string) | 列出知识库里有哪些书、哪些疾病主题。每条带 unit_id，下一步用 wiki_disclose 看章节目。 |
| wiki_disclose | unit_id (string), corpus_id (string), level (int) | 看某一本书或某一个目录节点下面有哪些章/节。只要标题和摘要，不要正文。 |
| wiki_assemble | unit_id (string)*, assemble_text (bool) | 按 unit_id 取出某一节已经挂上的正文，用来写证据。有 unit_id 时优先用它，不要再检索。 |
| wiki_hang | text_ids (list[string])* | 给已经拿到的 text_id 补上它所在书的章/节路径，每层带标题和 unit_id。 |
| retrieve | query (string)*, collections (list[string]) | 用新的检索句在文库里搜相关段落（关键词和意思一起搜）。 |
| retrieve_sparse | query (string)*, collections (list[string]) | 只按关键词精确搜，不看意思相近的段落。 |
| retrieve_dense | query (string)*, collections (list[string]) | 只按意思相近搜，不要求词面相同。 |
| fetch_safety | set_id (string)* | 按药名或药品 set_id 直接取出说明书里的安全六段（黑框警告、禁忌等），不搜教材。 |
| lookup_text | text_ids (list[string])* | 凭已有 text_id 取出未截断的原文和出处行号。 |

宿主注入会话与执行环境。工具清单不等于模型权限，用户确认才允许提交对话提案。纯查询也可能产生远程模型费用。

---

[字段与接口](15-field-reference.md)
