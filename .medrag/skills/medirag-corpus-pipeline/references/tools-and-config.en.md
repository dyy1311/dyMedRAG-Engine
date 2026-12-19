# Corpus tools and configuration

[中文](tools-and-config.md)

Use `python -m tools.corpus.<domain>.<module> --help` to inspect each command. Check the installed version before running it. Some tools write immediately. Keep a single writer and isolate a maintenance copy.

| Operation | Tools and checks |
| --- | --- |
| Acquire | `fetch.fetch_http` for named direct files. Use dedicated adapters only for authorized sources. Verify edition, license, attribution, completeness and digests. |
| Parse | `parse.parse_pdf`, `parse.parse_epub`, `parse.parse_cnxml` and `parse.parse_spl_v2` handle different formats. Check external PDF dependencies. Literature adapters may parse JATS inline. |
| Clean and label | Use the matching layer profile, preserve teaching text and references, and check disease tags and source attribution. Use heading governance only for named textbooks. |
| Quality | `qa.qa_corpus` checks the selected directory against a profile and manifest. `qa.audit_fields` checks cross-file invariants. `qa.corpus_patrol` checks freshness and integrity. |
| Registry and archive | Use [registration and recovery](workflow.en.md). Preserve both pre-change and post-change hashes when rewriting metadata. |

## Configure the target

Use corpus_config.yaml for paths, groups, sources, license switch, quality limits, quotas, journal filters and maintenance intervals. Keep the matching rag_config.yaml for field enums and license policy. The installed `tools/corpus/field_contract.py` defines field rules. Use primary disease names for the spectrum. Check MeSH and the derived matches separately. Preserve `l2_sections` when updating drug parsing.

| Layer | Check before proceeding |
| --- | --- |
| L1 and L4 | One work per ID, headings, textbook or guideline profile, source role, valid image references. Keep independently indexed clinical articles separate. |
| L2 | Check SPL version, labels, sections and safety data. Refresh A4 lookup and A5 safety separately. |
| L3 | Check real terms and synonyms before using them for matching. |
| L5 and L6 | Verify disease key, hit tier, journal selection, title, year, evidence tags, references and quota decisions. |

## Quality

Check noise ratio at most 0.0005, parsing fragments, metadata and minimum body length, allowed license, type and year, duplicate digests and profile-specific figures, references and citations. The duplicate report does not remove data. Verify truncation manually. For the normal corpus batch require at least 99.5% pass and no critical errors in the sample. Inspect the report per document. Never admit a failed document based on the aggregate.
