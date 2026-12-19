# _inbox 人为添加语料填写指南

[English](README.en.md)

把语料文件放入对应层子目录（`l1/` ~ `l6/`），并在**同目录**放一个伴生元数据文件
`{文件名去扩展名}.meta.json`（复制 `_TEMPLATE.meta.json` 对照修改）。
例：`nutrition_textbook.pdf` → 伴生 `nutrition_textbook.meta.json`。

请使用普通文件，正文文件名去掉扩展名后至少包含一个英文字母或数字，例如 `营养学-Nutrition2025.pdf`。标题可以保留中文。模板仅示范一份 L1 教材。先把许可、来源、年份、标题和类别换成文件的真实信息。不要沿用示例网址或默认许可。

## 必填三要素（缺一拒收，文件不移动）

| 字段 | 说明 |
|---|---|
| `license` | 按 `rag_config.yaml` 的 `license_policy` 填写真实许可，例如 `CC BY 4.0`。不把 `demo` 写入此字段，不用开发特批绕过来源核对 |
| `source_url` | 原文出处链接 |
| `year` | 出版/发布年份 |

## 开发期 demo 特批

保留 `demo` 入口。用户说“这篇用 `license: demo`”是在指定开发特批。实际文件必须分两栏填写。可复制[特批模板](_TEMPLATE.demo.meta.json)为 `Book.meta.json`，与 `Book.pdf` 放在同一层，替换示例内容。

| 已核实的情况 | `license` | `license_status` |
|---|---|---|
| 确知版权保留 | `All Rights Reserved` | `demo` |
| 查不到许可信息 | `unknown` | `demo` |
| 已知普通许可，例如 CC BY 4.0 | `CC BY 4.0` | `known`，收件时可省略 |

例如一篇已指定开发特批、查不到许可信息的教材可按下列格式填写。请替换来源、年份、标题和组名。

```json
{
  "license": "unknown",
  "license_status": "demo",
  "source_url": "https://example.org/original",
  "year": "2025",
  "title": "示例教材",
  "source_type": "textbook",
  "group": "l1_nutrition"
}
```

- `corpus_config.yaml` 的 `license.demo_enabled` 默认是布尔值 `true`。开启只允许逐篇特批。缺少特批状态、空许可、直接填 `"license": "demo"`、普通许可配 demo，或漏填来源和年份都会拒收。`exempt` 只涉及文献配额。
- 用 `python -m tools.corpus.manifest.ingest_inbox` 预览。逐项核对 `[开发特批]`、篇号及许可，再加 `--apply`。后续登记保留同一许可事实。总清单、分层清单、生命周期和切片均应保留特批状态。巡检在开关开启时报警但不因特批单独阻断。
- 设为 `false` 时收件箱拒收特批，含特批的总清单更新停止，巡检报异常。开关不会清除文件、已生成的 Wiki 或索引。开发特批不授予外发、分发或商用权限。交付时单独核对范围，商用检索用 `commercial` 排除特批及 NC、ND 条目。

## 强烈建议填写

| 字段 | 说明 |
|---|---|
| `group` | **学科/疾病标签，决定分发去向**。合法值见下表；缺失或非法时文件留在 inbox 并列入"待人工分类"清单（不拒收） |
| `title` | 真实标题（检索与溯源用） |
| `source_type` | 填英文枚举 `textbook`、`clinical_reference`、`guideline`、`review`、`frontier`、`terminology` 或 `drug_label`。中文值会被拒收 |
| `exempt` | L5/L6 文献如需豁免收录裁决竞争填 `true`（仍需全流程周期与打标，仅豁免配额裁决） |

## group 取值

按当前安装版本查询有效组名和疾病谱。使组名与收件箱所在层一致。

```bash
python -c 'from tools.corpus.manifest.ingest_inbox import GROUP_PREFIX, DISEASE_ORDER; print(sorted(GROUP_PREFIX)); print(list(DISEASE_ORDER))'
```

- L1 到 L4 只填组名，例如 `l1_nutrition`、`l4_guidelines`，分发到 `raw/{group}/`。
- L5 和 L6 使用 `l5_literature/diabetes` 等“组名/谱键”，分发到 `quality/`。漏填谱键可能落到 `unsorted`，需补分类后再继续。文献仍要打标及质检。

## 执行

```bash
# 预检（dry-run，零副作用）
python -m tools.corpus.manifest.ingest_inbox --json
# 确认后执行分发 + lifecycle raw 登记
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

跳过规则：`_` 前缀文件与本 README 不扫描。

## 重复执行和中断恢复

用 `--json` 预演并核对 `accepted` 的 file、dest、corpus_id 和 license_status，另列 `rejected` 和 `unclassified` 及原因。只给本次已确认的批次加 `--apply`，对照前后清单，核实 `moved` 与实际接收数一致。单篇失败留在原处，只有成功分发且核对过的篇目可继续。空列表或退出码 0 都不能单独证明整批成功。异常退出可能已有部分登记，按保存的预演逐篇核对目标与账本再续跑。

例如同批有合格、缺许可、缺分组和已占用目标四篇。核对预演 1 篇通过、2 篇拒收、1 篇待分类、0 篇移动。分发后应仅移动 1 篇，再次预演剩余 3 篇。最终篇号以分层登记为准。孤立的 .meta.json 在拒收中单列，不能自动丢弃或与新原件配对。目录不可使用软链接。


- 收件箱和目标目录须位于同一个支持硬链接的本地文件系统。每次只运行一个维护进程。预览和执行都检查目标正文、伴生文件与生命周期篇号。文件名会转为小写，非英文字母和数字折为下划线。例如 `Book-A.txt` 与 `book_a.pdf` 在同一组中会冲突。先核实来源和版次，换版走归档流程。
- 执行时先为正文建立硬链接，写好归一化伴生文件，再原子替换 `lifecycle_index.jsonl`。登记成功才清理收件箱。中断后保持输入不变，重新预览。目标与原件仍为同一文件、已生成的伴生内容与登记路径相符且已登记的原件指纹一致时，再执行 `--apply` 即可接续。此时修改收件箱原件会同时改变目标正文。
- 涉及冲突或只剩孤立伴生文件时，暂停该篇，核对目标正文、伴生信息和账本再处理，避免新资料误用旧伴生信息。退出码为 0 也要逐项查看拒收和待分类报告。
