# 02 · Architecture

[中文](../zh/02-architecture.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

An external agent manages the library. The user controls permissions, budget and final decisions. Building writes files and two indexes. The medical agent can query them and has no build commands.

![MediRAG](assets/architecture.svg)

[PNG](assets/architecture.png) · [SVG](assets/architecture.svg) · [Query flow diagrams](11-agent-and-modes.md)

Chat and Pixel clinic share a sign-in service and user process. The web proxy forwards /home-api to sign-in and the separate /api to the debug service. Sign-in owns the user list and process. The main loop requests tools. The host validates permissions, mode, evidence identifiers and output, performs retrieval and commits changes.

Sessions, records, sources and indexes stay on disk locally. Embedding receives text or queries, reranking receives queries and candidates, and language models receive review material, chapters or selected context. A chat proposal reaches the fixed record only after the user selects and confirms it.

---

[Quick start](01-quick-start.md) · [Configuration and privacy](03-configuration.md)
