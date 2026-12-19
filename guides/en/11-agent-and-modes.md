# 11 · Agent and answer modes

[中文](../zh/11-agent-and-modes.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

| 模式 / Mode | 执行方式 / Execution |
|---|---|
| rapid | Direct execution by host, effort hidden |
| fast | Clarification and direct answer |
| auto | Clarification, direct answer or stepwise analysis |
| deliberate | Clarification and stepwise analysis, potentially expensive |

The model proposes actions. The host checks mode, arguments, limits and authorization. The visible window defaults to four turns. Recent dialogue may be restored when summarization fails. Old summaries stay unchanged. For corrections specify time, speaker and negation. Answering and record proposals are independent tasks. Check saving separately.

A draft may be rejected and rewritten. Approved text can contain factual errors. Distinguish sources, recalled history, user-provided diagnoses and working hypotheses. Both audiences share retrieval. Professional hypotheses still require clinician confirmation.

---

[Retrieval and evidence](10-retrieval.md) · [Updates, migration and rollback](12-maintenance.md)
