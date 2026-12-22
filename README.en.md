# dyMediRAG

[中文](README.md) · [All guides](guides/en/README.md) · [Skills](.medrag/README.en.md)

MediRAG runs on your machine and helps explain medical sources. Build a library from material you have permission to use, then ask questions and follow-ups in the dyMed web app. MediRAG retrieves local passages and chapters and uses session facts to draft a reply. General readers see the answer and retrieval counts. Professional readers can also check the wording against source excerpts.

**Start with an empty engine.** No books, labels, terminology, indexes or populated Wiki are included. Register and explore the interface first. To test answers, build a library and configure cloud endpoints and a local Qdrant instance.

**For learning and explanation.** Models can omit qualifications, misattribute sources or confuse versions. Do not rely on responses for diagnosis, prescribing or triage. Cloud calls may incur charges and transmit conversation, health data and passages. Outbound field checks default to off. Start with synthetic inputs on a trusted personal machine and use loopback only.

[Quick start](guides/en/01-quick-start.md) · [Configuration and privacy](guides/en/03-configuration.md) · [Library setup and skills](guides/en/06-library-setup.md) · [Accounts, chat and Pixel clinic](guides/en/04-accounts-and-chat.md) · [Health records, slots and storage diagrams](guides/en/05-health-records.md) · [Troubleshooting and diagnostics](guides/en/13-troubleshooting.md)

## One message, two outcomes

> **Synthetic example**  Record my pollen allergy. What contraindications are listed for drug A?

Assume synthetic labels are installed and enabled, and Auto selects stepwise analysis. **Asking about drug A does not mean the user takes it.** The portrait chain extracts session facts. The medical chain uses them to retrieve passages and returns a summary and any follow-up questions to the main agent. The main agent rewrites the draft. The Python host checks citation IDs and wording before it can display the reply.

[![The medical chain reports back to the main agent. The host reviews the draft. Record edits need separate user approval.](guides/en/assets/one-turn.svg)](guides/en/assets/one-turn.svg)

**The reply can appear while the allergy is still awaiting confirmation.** The record change chain compares the message with the existing record and proposes edits. The host verifies the proposal ID and saves only the items the user selects and confirms. Cancelling the update leaves the original chat message intact.

[Agent handoffs](guides/en/02-architecture.md) · [Direct and stepwise answers](guides/en/11-agent-and-modes.md) · [12 portrait fields](guides/en/assets/portrait-slots.svg) · [Six drug label sections](guides/en/assets/safety-sections.svg)

## From an empty library to a verifiable answer

1. **Choose one source you have permission to use.** [Initialize a separate library](guides/en/06-library-setup.md). An external agent uses [four skills](.medrag/README.en.md) for intake, block review, indexing and the knowledge tree. Check [permissions, version and what may leave your machine](guides/en/07-source-intake.md) first.
2. **Check both indexes.** Follow the [indexing guide](guides/en/09-index-and-wiki.md) to split the source and write SQLite FTS5 rows and Qdrant points. For each collection, compare the expected passage count with both counts. Pick a `text_id` and trace it back to the chapter and lines in the source.
3. **Search for a distinctive phrase.** After loading the library, run the [retrieval probe](guides/en/10-retrieval.md). Inspect keyword matches, vector matches and reranked passages separately, then check the answer’s citations. The label layer is disabled by default. A missing section cannot establish safety.

## Tracing errors in a reply

A question about hemoglobin retrieved an unrelated allergen label. The final answer never cited it. To separate retrieval errors from generation errors, compare **the question, candidate documents, passages actually sent to the model and final citations**.

| Development check | Test conditions | Observed result |
|---|---|---|
| Irrelevant missing-section warnings on textbook questions | After limiting the warning to drug questions, the same five synthetic textbook questions ran with a real model and restricted retrieval. Two synthetic label versions served as a separate check on required warnings. | Questions with an irrelevant warning fell from 5/5 to 0/5. |
| Duplicate execution after a disconnect | Chromium and an HTTP server used a model stub across two viewport widths and two disconnect scenarios. The server matched retries by `turn_scope` and `send_id`. | Each send ran once in all four combinations. |

These development cases do not measure medical accuracy or clinical effectiveness. After a disconnect, [check the receipt and session state](guides/en/13-troubleshooting.md) before resending.

## Interface and developer resources

### Pixel clinic

Select a conversation after sign-in and open Pixel clinic. The two animated doctors and speech bubbles follow progress. Approved answers appear progressively. Return to chat to review the same turn. Record changes require confirmation.

[Architecture](guides/en/02-architecture.md) · [Project glossary](guides/en/14-glossary.md) · [Fields and interfaces](guides/en/15-field-reference.md) · [Tools and commands](guides/en/16-tool-reference.md)

Run `python .github/check_release.py` at the root of a full clone to check paths, empty templates and common credential patterns in HEAD and its ancestors. Review the contents and target branch before pushing. See the [CI workflow](.github/workflows/ci.yml) for the empty library and web build checks.

[Apache-2.0](LICENSE) · [Notices](NOTICE.md)
