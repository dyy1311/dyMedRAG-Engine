# 07 · Sources and intake

[中文](../zh/07-source-intake.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Check edition, license, attribution, source URL, processing and transfer permissions. Start with a complete UTF-8 Markdown textbook you can use, without external images. Respect logins and paywalls. PDF parsing needs additional dependencies. Optional site tools use npm ci at the source root separately from pnpm in web.

In the separate library put Model.md and Model.meta.json in corpus/_inbox/l1/. Enter real metadata using the [template](../../.medrag/skills/medirag-corpus-pipeline/assets/inbox/README.en.md).

```bash
python -m tools.corpus.manifest.ingest_inbox --json
python -m tools.corpus.manifest.ingest_inbox --json --apply
```

Preview first. Check accepted, rejected and unclassified before applying. Exit zero can include partial rejection. Verify moved and the original digest. Retrying unchanged input should move nothing. Resolve missing permissions first. Only individually approved development exceptions may use license_status=demo. Retain the actual license.

---

[Library setup and skills](06-library-setup.md) · [Parsing and review](08-parsing-and-review.md)
