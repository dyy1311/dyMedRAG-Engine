# MediRAG

[中文](README.md) · [All guides](guides/en/README.md) · [Skills](.medrag/README.en.md)

MediRAG helps readers explore medical sources on a local machine. Choose material you can use and ask an external agent to build a library with the four skills. The dyMed web app retrieves passages and chapters and answers follow-ups. General readers see the answer and retrieval counts. Professional readers can also inspect excerpts.

**Start with an empty engine.** No books, labels, terminology, indexes or populated Wiki are included. Register and explore the interface first. To test answers, build a library and configure cloud endpoints and a local Qdrant instance.

**For learning and explanation.** Models can omit qualifications, misattribute sources or confuse versions. Do not rely on responses for diagnosis, prescribing or triage. Cloud calls may incur charges and transmit conversation, health data and passages. Outbound field checks default to off. Start with synthetic inputs on a trusted personal machine and use loopback only.

[Quick start](guides/en/01-quick-start.md) · [Configuration and privacy](guides/en/03-configuration.md) · [Library setup and skills](guides/en/06-library-setup.md) · [Accounts, chat and Pixel clinic](guides/en/04-accounts-and-chat.md) · [Health records, slots and storage diagrams](guides/en/05-health-records.md) · [Troubleshooting and diagnostics](guides/en/13-troubleshooting.md)

### Pixel clinic

Select a conversation after sign-in and open Pixel clinic. The two animated doctors and speech bubbles follow progress. Approved answers appear progressively. Return to chat to review the same turn. Record changes require confirmation.

![Architecture](guides/en/assets/architecture.svg)

[Query flow diagrams](guides/en/11-agent-and-modes.md)

[Architecture](guides/en/02-architecture.md) · [Project glossary](guides/en/14-glossary.md) · [Fields and interfaces](guides/en/15-field-reference.md) · [Tools and commands](guides/en/16-tool-reference.md)

Run `python .github/check_release.py` at the root of a full clone to check paths, empty templates and common credential patterns in HEAD and its ancestors. Review the contents and target branch before pushing. See the [CI workflow](.github/workflows/ci.yml) for the empty library and web build checks.

[Apache-2.0](LICENSE) · [Notices](NOTICE.md)
