# 02 · Architecture

[中文](../zh/02-architecture.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

## How the main agent obtains an answer

[![The main agent calls the medical chain, rewrites the returned summary and sends the draft to the host](assets/agent-handoff.svg)](assets/agent-handoff.svg)

**The portrait chain** updates 12 session fields from the user’s words and the previous portrait. It distinguishes a personal statement from someone else’s hypothesis and an explicit denial from missing information. It neither retrieves sources nor writes to the long-term record.

**Stepwise analysis** starts with the main agent calling the medical chain. This subagent uses the portrait and retrieved passages to return a summary and any follow-up questions. The main agent rewrites the reply. **Direct answers** also update the portrait and retrieve passages, but skip the medical chain.

**The host** validates tool calls and reviews drafts. If a draft fails, the main agent uses the rejection reason and the same material for one rewrite. A second rejection keeps that draft out of view. Record proposals require separate confirmation. See [both paths in one turn](assets/one-turn.svg).

## Library, services and storage

An external agent manages the library. The user controls permissions, budget and final decisions. Building writes files and two indexes. The medical agent can query them and has no build commands.

![MediRAG](assets/architecture.svg)

[PNG](assets/architecture.png) · [SVG](assets/architecture.svg) · [Query flow diagrams](11-agent-and-modes.md)

Chat and Pixel clinic share a sign-in service and user process. The web proxy forwards /home-api to sign-in and the separate /api to the debug service. Sign-in owns the user list and process. The main loop requests tools. The host validates permissions, mode, evidence identifiers and output, performs retrieval and commits changes.

Sessions, records, sources and indexes stay on disk locally. Embedding receives text or queries, reranking receives queries and candidates, and language models receive review material, chapters or selected context. A chat proposal reaches the fixed record only after the user selects and confirms it.

---

[Quick start](01-quick-start.md) · [Configuration and privacy](03-configuration.md)
