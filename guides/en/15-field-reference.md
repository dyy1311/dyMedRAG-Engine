# 15 · Fields and interfaces

[中文](../zh/15-field-reference.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Corpus tools register source fields and chunks inherit them. Text lives under vector/text and nodes under vector/unit. These tables reflect payload_profiles in rag_config.yaml. Layer requirements override nullability.

## text_chunk

| Rule | Fields |
| --- | --- |
| required | record_type, layer, collection, subject, source_type, reference_role, license, license_status, year_status, work_title, source_path, text_id, corpus_id, content_hash |
| layer_required L2 | set_id, section_type, entity_type, entity_keys |
| layer_required L5 | citation |
| layer_required L6 | citation, updated_at |
| nullable | year, edition, url, vector_id, unit_id, ancestor_unit_ids, chunk_index, line_start, line_end, chunk_title, chapter, section, section_type, section_code, section_raw_title, entity_type, entity_keys, entity_ids, set_id, citation, updated_at, primary_disease, hit_tier, content_type, system_ids, system_labels, topic_ids, topic_labels |

## knowledge_unit

| Rule | Fields |
| --- | --- |
| required | record_type, layer, collection, subject, source_type, reference_role, license, license_status, year_status, work_title, source_path, corpus_id, unit_id, ancestor_unit_ids, unit_level, unit_level_name, child_unit_ids, member_text_ids, unit_path, unit_title, abstract_source |
| nullable | vector_id, parent_unit_id, unit_title_path, unit_abstract, line_start, line_end, content_hash, year, edition, url, citation, updated_at, primary_disease, hit_tier |

| Field | Type and owner | Meaning or example |
| --- | --- | --- |
| corpus_id | str · corpus | Work ID such as L1-TEX-model_md |
| source_path | str · corpus | Relative source file |
| year / year_status | int or str / str · corpus | Preserve actual date and unknown status |
| reference_role | str · corpus | Primary, supplementary or inapplicable. Supplementary alone cannot support advice |
| line_start / line_end | int · vector | Source span may include excluded lines |
| text_id / content_hash | str · vector | Lookup and version checks |
| unit_id / parent_unit_id | str · vector | Node and parent, absent at root |
| member_text_ids / ancestor_unit_ids | str[] · vector | Members and ancestors |
| unit_abstract | str · Wiki | Check abstract against source |
| archive_confirm / archive_status | object · host | Proposal and save status |
| turn_scope / send_id | hex string · host / client | Send together, each 32 lowercase hex characters, stable for retries |
| dialogs | array · host | Approved turns with user_query, ai_answer and trace |

| Enum | Values |
| --- | --- |
| record_type | text_chunk, knowledge_unit |
| layer | L1, L2, L3, L4, L5, L6 |
| source_type | textbook, clinical_reference, guideline, review, frontier, terminology, drug_label |
| reference_role | primary, supplementary, not_applicable |
| year_status | known, unknown, not_applicable |
| license_status | known, demo |
| entity_type | drug, disease, term |
| question_intent | medical, non_medical |
| content_type | body, container, administrative, package_label, cover, copyright, toc, heading, preface, acknowledgements, contributors, index, appendix, references, exercise, navigation, boilerplate, blank, off_topic, back_matter, unknown_need_review, need_human, table |
| decided_by | rule, model, human_exclude, human |
| blocked_reason | body_reclassify_over_limit, input_error, coverage_error, fingerprint_mismatch, ledger_invalid, qa_failed |
| chunk_status | pending, ready, failed |
| section_type | boxed_warning, indications, dosage_and_administration, dosage_forms_and_strengths, contraindications, warnings_and_cautions, adverse_reactions, drug_interactions, use_in_specific_populations, overdosage, description, clinical_pharmacology, clinical_studies, nonclinical_toxicology, drug_abuse_and_dependence, how_supplied, information_for_patients, references, administrative, package_label, container, other |

## Session interface

Signed-in clients use GET /home-api/api/user/session and POST /home-api/api/user/turn. X-MediRAG-User identifies the current account. Add the matching receipt to the example. Responses include user_id, session_id, prefs, dialogs and connected. Professional trace.recalls may contain excerpts. Errors include error.

```json
{"query":"HEARTAX42","answer_mode":"rapid","answer_lang":"zh","reasoning_effort":"low","patient":"","patient_custom":null,"keep_patient_live":false}
```

## Fixed record fields

[29 fields and 7 tracking logs](assets/record-slots.svg) · [Local files](assets/local-storage.svg) · [Saving and recovery](05-health-records.md)

Keep a valid `identity.timezone` when saving changes. Leave unknown facts blank. In the table, `always` means the log is always available. For `spectrum`, availability depends on diagnoses and history in the record.

| patient_config.yaml | Field | Meaning |
| --- | --- | --- |
| identity | age_band | age band |
| identity | sex | sex |
| identity | timezone | timezone |
| pe | height_cm | height in cm |
| pe | weight_kg | weight in kg |
| pe | vision_left | left-eye vision |
| pe | vision_right | right-eye vision |
| pe | hearing_left | left-ear hearing |
| pe | hearing_right | right-ear hearing |
| pe | left_upper_muscle_strength | left upper-limb strength |
| pe | right_upper_muscle_strength | right upper-limb strength |
| pe | left_lower_muscle_strength | left lower-limb strength |
| pe | right_lower_muscle_strength | right lower-limb strength |
| pe | skin | skin |
| pe | pe_other | other physical findings |
| history | past_history | past history |
| history | personal_history | personal history |
| history | disclosed_symptoms | symptoms mentioned in prior conversation |
| history | past_meds | past medications |
| history | surgery | surgical history |
| history | major_disease_treatment | major disease and treatment history |
| current | chief_complaint | recent situation |
| current | recent_meds | recent medications |
| current | allergies | allergies |
| current | diagnosis_anchor | diagnosis already given by a medical institution |
| investigations | laboratory | laboratory tests |
| investigations | imaging | imaging |
| investigations | ancillary | ancillary tests |
| investigations | pathology | pathology |
| trackers | glucose_log | always  |
| trackers | bp_log | always  |
| trackers | dyspnea_cough_sputum_log | spectrum copd |
| trackers | angina_log | spectrum coronary_artery_disease |
| trackers | ejaculation_time_log | spectrum premature_ejaculation |
| trackers | erection_log | spectrum erectile_dysfunction |
| trackers | intercourse_log | spectrum erectile_dysfunction, premature_ejaculation, male_infertility |

## Local files

Account paths start at `users/<user_id>/` under the data directory. Each session has its own `sessions/<session_id>/` subdirectory.

| Location | File | Contents |
|---|---|---|
| Account | `health.json`, `health_log.jsonl` | Encrypted record and encrypted change log |
| Account | `debug/history.sqlite3` | Diagnostics |
| Session | `ledger.jsonl`, `chain_log.jsonl` | Messages and events, chain activity |
| Session | `session_page.json` | Session slots under `portrait`, retrieval results and the periodic review counter |
| Session | `dialog_summary.json` | Summary and the last turn it covers |

## Portrait slots

Inputs are the message, patient data and prior portrait. No textbook search runs here. [Open slot map](assets/portrait-slots.svg)

With no new facts, `keep` carries the prior value forward. Use 未提供 for an unreported fact and preserve explicit denials separately. Portrait slots have empty `evidence_ids`.

| Slot | What it holds | Evidence ID requirement |
|---|---|---|
| `presentation.main_symptoms` | Main symptoms as reported | — |
| `presentation.contradictions` | Conflicting statements in the account | — |
| `presentation.accompanying_symptoms` | Accompanying symptoms | — |
| `presentation.current_status` | Current state and timing | — |
| `treatment.current_plan` | Current treatment plan | — |
| `treatment.previous_treatment` | Prior treatment | — |
| `treatment.treatment_effect` | Reported response to treatment | — |
| `treatment.drug_review` | Recent medication entries and changes | — |
| `drug_mention.names` | Names from recent use and this question | — |
| `investigation_view.findings` | Findings present in the input | — |
| `investigation_view.trends` | Changes across reported tests | — |
| `history_view.past` | Past history provided in the input | — |

## Medical slots

Stepwise analysis uses personal facts and visible evidence. Only needed slots are revisited. [Open slot map](assets/medical-slots.svg)

ID means a visible evidence identifier. The two set_id fields require a label ID. These rules apply to ordinary entries. Host-defined skip messages are handled separately. The spelling `clinical.drug_indentity` matches the code.

| Slot | What it holds | Evidence ID requirement |
|---|---|---|
| `mechanism.symptoms` | Possible origins of the symptoms | ID |
| `mechanism.system` | Organs or systems involved | ID |
| `mechanism.process` | Processes linking the findings | ID |
| `mechanism.basis` | Basic science behind the mechanism | ID |
| `diagnosis.primary` | Leading hypothesis for clinical review | ID |
| `diagnosis.differential` | Alternative explanations | ID |
| `diagnosis.suspected` | Possibilities still unconfirmed | — |
| `diagnosis.review_notes` | Review notes and open issues | — |
| `clinical.drug_indentity` | Identity of each drug | — |
| `clinical.drug_info` | Six label sections and any gaps | set_id |
| `clinical.drug_guide` | Explanation grounded in the label | set_id |
| `clinical.guideline_treatment` | Applicable guideline principles | ID |
| `clinical.frontier` | Recent research and its limits | ID |
| `summary.self_review` | Checks and corrections before synthesis | — |
| `summary.disease_principle` | Synthesis of disease mechanisms | ID |
| `summary.judgment` | Assessment based on the evidence | — |
| `summary.final_summary` | Answer material for the main loop | — |
| `summary.if_next` | Next personal fact to ask about | — |

---

[Project glossary](14-glossary.md) · [Tools and commands](16-tool-reference.md)
