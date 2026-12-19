# 07 · 来源与收件

[English](../en/07-source-intake.md) · [目录](README.md) · [MediRAG](../../README.md)

先核实版本、许可、署名、来源 URL、允许的处理及外发范围。优先自备有权使用的 UTF-8 Markdown 整篇教材。首篇使用无外置图片的独立文件。不要绕过登录或付费墙。PDF 需要额外解析依赖。可选站点抓取脚本使用源码根的 npm ci，与网页的 pnpm 安装分开。

在独立库的 corpus/_inbox/l1/ 放置 Model.md 和 Model.meta.json。按[模板](../../.medrag/skills/medirag-corpus-pipeline/assets/inbox/README.md)填写实际值。

```bash
python -m tools.corpus.manifest.ingest_inbox --json
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

第一条仅预演，核对 accepted、rejected 和 unclassified 后才运行第二条。即使退出码为 0 也可能部分拒收。核对 moved 和原件指纹，重跑未变输入不应再移动。缺许可先补证据，受限资料仅经用户逐项授权用于开发，真实 license 不变，另填 license_status=demo。

---

[空库与建库技能](06-library-setup.md) · [解析与审核](08-parsing-and-review.md)
