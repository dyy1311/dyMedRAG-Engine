# 11 · How a query becomes a reply

[中文](../zh/11-agent-and-modes.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

> **Synthetic example**  “Record my pollen allergy and explain the blue marker in the textbook model.”

Assume you are signed in, the textbook is indexed and you selected Auto. This message has two goals. Explaining the marker requires textbook evidence. Recording an allergy requires a proposal for you to review. **A reply can appear while the record is still waiting for your approval.** The diagrams show one possible path. The order depends on the actions chosen for this turn.

[Main loop](assets/query-flow.svg) · [Portrait and medical analysis](assets/medical-flow.svg) · [Record changes](assets/archive-flow.svg) · Open a diagram separately to zoom in on a small screen.

## 01　Choose the tasks for this turn

![The service checks the receipt, handles the selected tasks and shows the draft only after validation.](assets/query-flow.svg)

The web app identifies a send using `turn_scope` and `send_id`. If the last request matches in the same scope and its result is available, the service returns that result. If work is ongoing, the session changed or the result is uncertain, refresh and check the history first. [Troubleshoot receipts](13-troubleshooting.md)

| Mode | Path for a medical question |
|---|---|
| Rapid `rapid` | Classify intent first. For a medical question the host caches the message and immediately runs the direct path with thinking disabled. It skips multi-task selection. |
| Fast `fast` | Clarify if needed. Use the direct path to answer. |
| Auto `auto` | Clarify, answer directly or analyze step by step. |
| Deliberate `deliberate` | Clarify if needed. Use stepwise analysis, which may cost more. |

In the last three modes, the initial task set stays fixed throughout the turn. If the model selects both `archive_change` and `answer`, it can compare records before or after gathering answer material. Each task gets at most one attempt. If the model selects no next action, the host picks up an outstanding record comparison first, then the answer. A record-only request may return just a proposal or a no-change status. With no tasks declared, the host can hold the question and ask for clarification.

The default window shows four turns. If summarization fails, recent dialogue may be restored. Old summaries stay unchanged. The default limits are six tool calls, six rejected actions counted separately and three lookups. The host marks unattempted tasks as incomplete and keeps any results already obtained.

## 02　Connect personal facts to evidence

![Both paths update the portrait. Stepwise analysis checks for prior medical content, selects fields to revise, searches for evidence and reviews the result.](assets/medical-flow.svg)

1. **Portrait chain.** Organize personal facts without retrieval tools. In the example, keep the user's allergy separate from the textbook content. Missing information differs from an explicit denial. For corrections, specify the person, time and what was denied.
2. **Direct and stepwise paths.** The direct path retrieves evidence and prepares answer material. The medical chain handles stepwise analysis. With no prior medical content it starts from scratch. On a follow-up the model selects fields to revise based on changes in facts. The host handles medication changes separately and requests a fresh summary and follow-up.
3. **Initial retrieval.** Use the message, portrait and any existing diagnosis anchor to select available collections. Check the marker's meaning in the source text. The medical chain can consult the Wiki, text, indexes or drug safety sections. A changed, current drug mention may activate additional drug checks. Missing label evidence cannot establish safety. [Check retrieval results](10-retrieval.md)
4. **Reply checks.** The draft uses the available material and the status of the record task. Both audiences share retrieval. A clinician still needs to verify working hypotheses in the professional view. If the draft fails, the model rewrites it once using the same material. A second rejection withholds the draft. Text checks cannot guarantee medical accuracy.

## 03　Review and save a record change

![An in-turn or periodic comparison can propose edits. The user can request revisions or confirm selected changes. Stale requests are rejected and saved entries are not appended twice.](assets/archive-flow.svg)

- **In-turn comparison** uses the original message, the model's key points, the portrait available at that moment and the saved record. It can read this message even if the portrait has yet to refresh. Existing facts can yield `keep`. Dropping all requested points counts as failure.
- **Periodic comparison** compares the saved record with the portrait. By default, two eligible successful replies accumulate first. The check then runs after the **next** eligible reply if no in-turn comparison was attempted. Running a comparison resets the count. A temporary record pauses counting and periodic checks.
- **Confirmation.** In this example select the allergy entry, leave the edit box empty and confirm. If you enter instructions, the system revises only the selected suggestions and asks you to confirm again. Canceled and unchecked items stay unwritten. If a save succeeds but session feedback is interrupted, recovery restores just the feedback. [Manage and recover records](05-health-records.md)

## Follow the code

| Diagram area | Implementation |
|---|---|
| Receipts, intent and tasks | [Web service](../../tools/frontend/server.py) · [Main loop](../../tools/agent/session/main_turn.py) · [Rapid mode](../../tools/agent/session/modes.py) · [Limits and modes](../../context_config.yaml) |
| Portrait, search and medical chain | [Direct path](../../tools/agent/no_thought_chain/chain.py) · [Stepwise path](../../tools/agent/session/chain_fill.py) · [Chain loop](../../tools/agent/thought_chain/graph.py) · [Steps and tools](../../agent_config.yaml) |
| Draft, release and record changes | [Draft and rewrite](../../tools/agent/session/reply.py) · [Reply checks](../../tools/agent/session/exit.py) · [Record comparison](../../tools/agent/change_chain/run.py) · [Confirmation and recovery](../../tools/agent/change_chain/host.py) |

These diagrams use Agently TriggerFlow offline to map possible transitions in the source code. Dashed arrows return to an earlier step. Branches do not imply simultaneous execution. Running MediRAG requires no Agently installation.

---

[Retrieval and evidence](10-retrieval.md) · [Updates, migration and rollback](12-maintenance.md)
