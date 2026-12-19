# 16 · Tools and commands

[中文](../zh/16-tool-reference.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

## Command line

From the project root inspect python -m tools.<module> --help. Follow first-book order. Verify preview targets before adding --apply. Manifest generation, offsets and user services can write directly. Restore a complete prior copy for rollback.

| tools.* | Inputs and effects |
| --- | --- |
| init_library TARGET | Source → preview or create a workspace |
| corpus.manifest.ingest_inbox --json | Metadata → plan or move files |
| corpus.manifest.prepare_textbook --raw PATH | Source → staged registration, --revision for replacement |
| corpus.manifest.update_manifest / build_layer_manifests / build_lifecycle_index | Registrations → write manifests and lifecycle |
| corpus.qa.corpus_patrol --mode full / audit_fields / qa_corpus | Read registered files and write checks |
| chunk.segment.detect_blocks / chunk.qa.review_body | Accepted text → blocks and paid review |
| chunk.manifest.writeback_manifest / chunk.qa.qa_chunk | Review → update status and verify digests |
| chunk.qa.finalize / chunk.qa.hashchain | Authorized decisions and version refresh |
| vector.build_chunks --require-ready / build_embed | Approved input → slices and paid embedding |
| vector.build_index / build_sparse | Vectors and text → dual indexes |
| wiki.build_abstract / disclose / hang | Paid abstract write, then read hierarchy |
| retrieval.offsets / build_l2_safety | Update lookup or safety projection |
| retrieval.probe --all --query QUERY | Search a ready engine, potentially billed |
| frontend.server / frontend.login_shell | Local services with runtime writes |

## Session tools

| Action | Arguments, * required | Purpose and scope |
| --- | --- | --- |
| cache_query | — | Store this sentence in the session window, then let the main agent ask whether to add more. |
| execute(direct) | — | Answer now from the text already in the window. |
| execute(chain) | — | Run the complex medical thought chain on the text already in the window. |
| read_ledger | dialog_id (integer), keywords (string) | Reread user messages, approved replies and successful actions. A proposal alone does not mean a change was saved. You may find sentences by keyword. Do not change existing entries or search the corpus. |
| read_portrait | — | Reread this session's personal portrait. Returns slot names, presence and current text. |
| read_recall | — | Reread recall already kept in this session. Do not start a new search. |
| host_archive_change | — | The host compares the portrait with the health archive on its own interval. Do not choose this. |
| model_archive_change | points (string) | Turn the facts to store into archive confirmation lines. The host attaches this turn's query. |
| archive_write | — | Write the archive lines the user checked into the health archive. |

## Analysis tools

| Action | Arguments, * required | Purpose and scope |
| --- | --- | --- |
| wiki_catalog | corpus_id (string) | List the books and disease topics in the knowledge base. Each item has a unit_id; next use wiki_disclose to see chapters. |
| wiki_disclose | unit_id (string), corpus_id (string), level (int) | Show the chapters or sections under one book or one catalog node. Titles and abstracts only, not body text. |
| wiki_assemble | unit_id (string)*, assemble_text (bool) | Fetch the body text already attached to one section by unit_id, for citing as evidence. Prefer this over searching again when you have a unit_id. |
| wiki_hang | text_ids (list[string])* | For text_ids you already have, attach the in-book chapter/section path, with a title and unit_id on every layer. |
| retrieve | query (string)*, collections (list[string]) | Search the library for relevant passages with a new query (keyword and meaning together). |
| retrieve_sparse | query (string)*, collections (list[string]) | Search by exact keywords only; ignore passages that are merely similar in meaning. |
| retrieve_dense | query (string)*, collections (list[string]) | Search by similar meaning only; the wording does not have to match. |
| fetch_safety | set_id (string)* | Fetch the six drug-label safety sections (boxed warning, contraindications, and so on) by drug name or set_id; do not search textbooks. |
| lookup_text | text_ids (list[string])* | Fetch the untruncated source text and line numbers from a text_id you already have. |

The host supplies session and runtime. Registration does not grant the model permission to write. Chat proposals need user confirmation. Read-only searches can incur model charges.

---

[Fields and interfaces](15-field-reference.md)
