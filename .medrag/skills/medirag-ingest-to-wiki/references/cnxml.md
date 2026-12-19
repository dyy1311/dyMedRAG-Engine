# 从 OpenStax CNXML 构建教材正文

[English](cnxml.en.md)

在已创建的独立工程根运行。只处理用户选定且有权使用的版本。先核对书目和许可，记录原件、出处、署名、版本和改动。转换器读取本地文件，不下载媒体，不调用模型，不代填许可。收件、清洗和审核沿用[首篇教程](first-book.md#第二步-收件与离线验收)。

## 准备原件

已有本地副本时，令 `STAGE` 指向含 `book.xml` 和 `modules/m编号/index.cnxml` 的目录，直接进入预演。`book.xml` 为同版 collection XML。核对书目中各章实际模块的顺序和指纹，不按文件名排序或混用版本。

下面的 Linux Bash 样例仅用于重放 OpenStax [Anatomy and Physiology 2e 第一章](https://openstax.org/books/anatomy-and-physiology-2e/pages/1-introduction)。[该提交的许可](https://raw.githubusercontent.com/openstax/osbooks-anatomy-physiology/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd/LICENSE)为 CC BY 4.0。只取第一章八个模块。用户同意获取这份样本后才执行。使用 Bash 会话，逐段检查退出码。记录 STAGE 的实际位置，断流时复用该目录。更换来源时重新核对许可与可信指纹。

```bash
set -e
STAGE=$(mktemp -d)
echo "$STAGE"
BASE=https://raw.githubusercontent.com/openstax/osbooks-anatomy-physiology/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd
python -m tools.corpus.fetch.fetch_http "$BASE/collections/anatomy-and-physiology-2e.collection.xml" "$STAGE/book.xml" --expected any --sha256 5a564a7e28abffaabc2563be429b044fe71406782a8486ca360a450108ec81bf
while read -r MID SHA; do
    mkdir -p "$STAGE/modules/$MID"
    python -m tools.corpus.fetch.fetch_http "$BASE/modules/$MID/index.cnxml" "$STAGE/modules/$MID/index.cnxml" --expected any --sha256 "$SHA"
done <<'MODULES'
m45981 4cbf447e495eb0b5880d6fa6d03d67a98acda67161b339c1699e2d7161ba8ee0
m45983 42bd87b82de679c1c237cbd625852b20da825eba238b9dd8d4425027dfc13858
m45985 d0b41a2a363398aaa29dc5492ffe4c844977ca35152bc102c4ee0b9287e1eba9
m45986 ff522a8404ca744e51c960932da1b7fcd1cbc3d1e625354745c83d878a29e185
m45988 8c61e4ba7f8075e8c818da3e3608daf209249a334314ec72a33e85f8f071a8a0
m45989 f88d742753409b3cbc076ff79d051bcd479fdc154c33c0f2c729f4d0675d1212
m45990 a9b83b1305a25ce4519f6e68670bb7e6eae132dd5880048bb0f420efff2b29f9
m45991 bf39ad74a88e8828033a91b73a0ecce23da5942f4972fb257f70d0c8fd4311b9
MODULES
```

## 预演和写入

章号从 1 开始，按目录中直接含模块的分组编号。分部只展开，书级独立前言不计章。选择多章可用 `--chapter 1 2`，输出按原目录排序。每章一个 H1，每模块一个 H2，内节继续下降。当前 Wiki 的 H3 与 H4 在四层模式下都投影到小节层级。

```bash
python -m tools.corpus.parse.parse_cnxml --collection "$STAGE/book.xml" --modules "$STAGE/modules" --chapter 1 --out "$STAGE/Body.md"
```

先核对 `modules` 的顺序、逐件 SHA-256、`figures`、`tables` 和 `excluded`。记录本次 JSON，书目指纹不代表每件模块均属同版。固定样例应有 8 个模块、19 幅图、0 个表、排除 41 道练习，输出 SHA-256 为 `56ddceee45980abbd28d8e062f8a0c23cc6ed9b5507428ac1d59c989fecf5a0a`。确认无误后执行。

```bash
python -m tools.corpus.parse.parse_cnxml --collection "$STAGE/book.xml" --modules "$STAGE/modules" --chapter 1 --out "$STAGE/Body.md" --apply
```

`planned` 表示仅预演，`written` 表示新建，`unchanged` 表示原件内容一致。目标父目录须存在并支持硬链接发布。非零退出时停止，不用旧结果继续。发现不同版本时换新暂存目录，已登记资料走[修订流程](first-book.md#同名教材正文修订)。

**投影范围**。保留正文和教学专栏、术语、常用上下标、项目列表和简单矩形表。图表引用使用本章源顺序生成的局部编号，原 ID 见预演报告。图像、图注、学习目标、交互提示、习题、小结、标有 `class="references"` 的书目节和术语表不入正文。书目节计入 `excluded.section`，其中的书目节数另见 `excluded.references`。按空白分隔的 class 标记识别，不按段落关键词删除。保留 XML，以便查回书目。此路线不能用于必须读图才能成立的材料。跨模块空引用、合并单元格、公式及未识别的正文结构需人工核实，不能把失败的部分当成空章节放行。

## 样例收件

仅在空工程首次收件时执行。先抽读正文和图号。按实际版本填写来源和许可，不使用开发特批。为便于对照，以下名称和元数据与本次验收一致。

```bash
python - "$STAGE/Body.md" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

data = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(data).hexdigest() != "56ddceee45980abbd28d8e062f8a0c23cc6ed9b5507428ac1d59c989fecf5a0a":
    sys.exit("样例指纹不同，请核对来源")
target = Path("corpus/_inbox/l1/Body.md")
meta = target.with_suffix(".meta.json")
if any(p.exists() or p.is_symlink() for p in (target, meta)):
    sys.exit("同名文件已存在，请先核对收件状态")
with meta.open("x", encoding="utf-8") as stream:
    json.dump(dict(title="OpenStax, Anatomy and Physiology 2e — Chapter 1 An Introduction to the Human Body (text adaptation without images and exercises)",
                   source_url="https://github.com/openstax/osbooks-anatomy-physiology/tree/6f01e267ceaa69f1dfcb54f30a34dfd9d49041cd",
                   year=2022, license="CC BY 4.0", source_type="textbook",
                   group="l1_anatomy", reference_role="primary"), stream)
with target.open("xb") as stream:
    stream.write(data)
PY
python -m tools.corpus.manifest.ingest_inbox --json
```

确认仅接收 Body.md、无拒收或未分类后，继续[第二步](first-book.md#第二步-收件与离线验收)的收件应用、四态准备和巡检。命令中用 Body.md 替换 Model.md，最终篇号以 `prepare_textbook` 为准，样例为 `L1-TEX-body_md`。真实模型前再次核对允许发送的范围和开销。审核后检查 1 章、8 个模块、26 个内节能否读到。抽查章首、章中和末段，核对切片能否挂回具体行。
