# 11 · How a query becomes a reply

[中文](../zh/11-agent-and-modes.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

> **Synthetic example**  “Record my pollen allergy. What contraindications are listed for drug A?”

Assume Auto selects stepwise analysis. A stands for a recognized synthetic drug name. The prior turn mentioned no drugs. For this example, local labels are installed and enabled. The user wants label evidence and a record update. **A reply can appear while the record is still waiting for approval.** Diagram 01 shows one possible order.

[01 Main loop](assets/query-flow.svg) · [02 Portrait and analysis](assets/medical-flow.svg) · [03 Record changes](assets/archive-flow.svg) · [04 Drug branch](assets/drug-flow.svg) · [05 Safety sections](assets/safety-sections.svg) · [06 Portrait slots](assets/portrait-slots.svg) · [07 Medical slots](assets/medical-slots.svg)

Open a diagram separately to zoom in on a small screen.

## 01　Choose the tasks for this turn

![A changed, nonempty drug name set activates the drug branch within this turn. Label results feed clinical analysis and reply checks.](assets/query-flow.svg)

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

1. **Portrait chain.** Organize personal facts without retrieval tools. Separate the allergy history from the question about drug A. Missing information differs from an explicit denial. For corrections, specify the person, time and what was denied.
2. **Direct and stepwise paths.** The direct path retrieves evidence and prepares answer material. The medical chain handles stepwise analysis. With no prior medical content it starts from scratch. On a follow-up the model selects fields to revise based on changes in facts. The host handles medication changes separately and requests a fresh summary and follow-up.
3. **Initial retrieval.** Use the message, portrait and any existing diagnosis anchor to select available collections. Check contraindications against the relevant label. The medical chain can consult the Wiki, text, indexes or drug safety sections. A changed, current drug mention may activate additional drug checks. Missing label evidence cannot establish safety. [Check retrieval results](10-retrieval.md)
4. **Reply checks.** The draft uses the available material and the status of the record task. Both audiences share retrieval. A clinician still needs to verify working hypotheses in the professional view. If the draft fails, the model rewrites it once using the same material. A second rejection withholds the draft. Text checks cannot guarantee medical accuracy.

## 03　Review and save a record change

![An in-turn or periodic comparison can propose edits. The user can request revisions or confirm selected changes. Stale requests are rejected and saved entries are not appended twice.](assets/archive-flow.svg)

- **In-turn comparison** uses the original message, the model's key points, the portrait available at that moment and the saved record. It can read this message even if the portrait has yet to refresh. Existing facts can yield `keep`. Dropping all requested points counts as failure.
- **Periodic comparison** compares the saved record with the portrait. By default, two eligible successful replies accumulate first. The check then runs after the **next** eligible reply if no in-turn comparison was attempted. Running a comparison resets the count. A temporary record pauses counting and periodic checks.
- **Confirmation.** In this example select the allergy entry, leave the edit box empty and confirm. If you enter instructions, the system revises only the selected suggestions and asks you to confirm again. Canceled and unchecked items stay unwritten. If a save succeeds but session feedback is interrupted, recovery restores just the feedback.

[How the app saves slots and records](assets/record-flow.svg) · [Illustrated health records guide](05-health-records.md)

## 04　When does the drug branch run?

![Direct answers can use labels. Stepwise analysis adds identification, six-section review and explanation only if the recognized drug name set changed and is nonempty.](assets/drug-flow.svg)

Compare the names in `drug_mention.names` across turns. A change in the wording of a medication entry alone does not trigger this branch.

| Previous → current | Stepwise analysis |
|---|---|
| None → A, or A → A and B | The set changed and is nonempty. Include the three steps and check each current drug. |
| A → A | Do not restart the branch, even if the description changed while the name set stayed the same. |
| A → none | Skip the three steps. Clear and lock the drug slots so an earlier label conclusion is not carried over. |

**Within this turn.** The portrait identifies A. The host includes the drug branch. After initial retrieval, mechanism analysis and hypothesis review, the model identifies the product, checks the six sections and explains the evidence. The host checks that cited `set_id` values match the retrieved drugs and asks for a correction within the step limit if necessary. Clinical analysis, self-review and synthesis follow before the main loop drafts a reply. Record changes still follow diagram 03. The direct path can also look up recent medicines and names recognized in the question without running this three-step branch.

## 05　What does each safety section tell you?

![In this synthetic example, contraindications, warnings and precautions, adverse reactions and specific populations have text. The boxed warning and interactions have no retrieved text.](assets/safety-sections.svg)

MediRAG selects six safety categories in [configuration order](../../rag_config.yaml). The descriptions follow [US prescription labeling rules in 21 CFR § 201.57(c)](https://www.ecfr.gov/current/title-21/chapter-I/subchapter-C/part-201/subpart-B/section-201.57). The six sections cannot replace the complete label.

| Section and project field | What to look for | Limits |
|---|---|---|
| Boxed warning `boxed_warning` | Which serious risks receive special prominence, such as risks of death or serious injury? | Not every label has a box. Missing text cannot rule out serious risk. |
| Contraindications `contraindications` | Under which stated conditions should this product not be used? | Check the exact conditions. A precaution alone does not establish a contraindication. |
| Warnings and precautions `warnings_and_cautions` | Which risks need attention? What preventive steps, monitoring or responses does the label describe? | These are distinct from prohibitions. The field maps the label heading Warnings and Precautions. |
| Adverse reactions `adverse_reactions` | Which reactions were reported? Are study populations, rates or postmarketing reports available? | A listing alone cannot establish the cause of an individual's symptoms. |
| Drug interactions `drug_interactions` | Which combinations may alter effects, exposure or risk? What management conditions does the label specify? | An unlisted combination is not proven safe. |
| Use in specific populations `use_in_specific_populations` | What information or limitations apply to pregnancy, lactation, children, older adults or other groups? | Keep conclusions within the stated population and conditions. Preserve uncertainty when data are limited. |

**Reading the example.** Four sections returned text. An `ok` result for contraindications means there is text to read. Inspect the conditions it specifies. The interactions section is `missing`, so the result cannot establish whether a combination is safe. If the product identity or database is uncertain, [check the lookup first](10-retrieval.md).

## 06　Portrait chain slots

![Twelve personal facts cover symptoms and current state, treatment, recognized drug names, tests and history.](assets/portrait-slots.svg)

The portrait organizes reported facts. Asking about the contraindications for A may put A in `drug_mention.names` for lookup. It does not justify adding A to the person's medication history in `treatment.drug_review`. Retain unchanged facts and distinguish unknown information from explicit denials. See the [portrait field table](15-field-reference.md#portrait-slots).

## 07　Medical chain slots

![The medical chain has 15 core slots. Three optional slots cover drug identity, label evidence and explanation between hypothesis review and clinical analysis.](assets/medical-slots.svg)

The medical chain connects facts to evidence. For example, `presentation.main_symptoms` captures the person's report, while `mechanism.symptoms` explores possible mechanisms. The three drug slots cover identity, safety information and explanation. The last two require label IDs. The summary supplies draft material. Working hypotheses do not automatically enter the saved record. See the [medical field table](15-field-reference.md#medical-slots).

## Follow the code

| Diagram area | Implementation |
|---|---|
| Receipts, intent and tasks | [Web service](../../tools/frontend/server.py) · [Main loop](../../tools/agent/session/main_turn.py) · [Rapid mode](../../tools/agent/session/modes.py) · [Limits and modes](../../context_config.yaml) |
| Portrait, search and medical chain | [Direct path](../../tools/agent/no_thought_chain/chain.py) · [Stepwise path](../../tools/agent/session/chain_fill.py) · [Chain loop](../../tools/agent/thought_chain/graph.py) · [Steps and tools](../../agent_config.yaml) |
| Draft, release and record changes | [Draft and rewrite](../../tools/agent/session/reply.py) · [Reply checks](../../tools/agent/session/exit.py) · [Record comparison](../../tools/agent/change_chain/run.py) · [Confirmation and recovery](../../tools/agent/change_chain/host.py) |
| Drug branch and label evidence | [Name changes](../../tools/agent/session/review.py) · [Step order](../../tools/agent/thought_chain/prompt.py) · [Candidates](../../tools/agent/thought_chain/tools.py) · [Section lookup](../../tools/retrieval/l2.py) |

The first four diagrams use Agently TriggerFlow offline to map possible transitions in the source code. Dashed arrows return to an earlier step. Branches do not imply simultaneous execution. Running MediRAG requires no Agently installation.

---

[Retrieval and evidence](10-retrieval.md) · [Updates, migration and rollback](12-maintenance.md)
