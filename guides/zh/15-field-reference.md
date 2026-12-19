# 15 · 字段与接口

[English](../en/15-field-reference.md) · [目录](README.md) · [MediRAG](../../README.md)

来源字段由语料工具登记，切片继承。正文文件在 vector/text，节点在 vector/unit。以下取自 rag_config.yaml 的 payload_profiles。required 必填，nullable 可空，分层要求优先。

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

| 字段 | 类型与归属 | 含义或例子 |
| --- | --- | --- |
| corpus_id | str · corpus | 作品编号，如 L1-TEX-model_md |
| source_path | str · corpus | 相对来源路径 |
| year / year_status | int or str / str · corpus | 保留真实年份与未知状态 |
| reference_role | str · corpus | 主、辅或不适用，辅助资料不能独立支持建议 |
| line_start / line_end | int · vector | 原文行范围，可能跨越被排除行 |
| text_id / content_hash | str · vector | 查正文与核对版本 |
| unit_id / parent_unit_id | str · vector | 目录节点，根无上级 |
| member_text_ids / ancestor_unit_ids | str[] · vector | 成员和祖先引用 |
| unit_abstract | str · Wiki | 章节摘要，须回查原文 |
| archive_confirm / archive_status | object · host | 确认项与写入状态 |
| turn_scope / send_id | hex string · host / client | 成对提交，各 32 位小写十六进制，同一重试保持不变 |
| dialogs | array · host | 已放行问答，含 user_query、ai_answer、trace |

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

## 会话接口

在登录页面使用 GET /home-api/api/user/session 与 POST /home-api/api/user/turn。页面用 X-MediRAG-User 标识当前账号。请求如下，实际发送带同次回执。响应包含 user_id、session_id、prefs、dialogs、connected。专业 trace.recalls 可含摘录。错误体包含 error。

```json
{"query":"HEARTAX42","answer_mode":"rapid","answer_lang":"zh","reasoning_effort":"low","patient":"","patient_custom":null,"keep_patient_live":false}
```

## 固定档案字段

[29 个基础字段与 7 个追踪槽](assets/record-slots.svg) · [本地文件图](assets/local-storage.svg) · [保存与恢复](05-health-records.md)

保存变更时保留有效的 `identity.timezone`。其他未知字段可留空。下表中 `always` 表示常开，`spectrum` 表示按档案中的已给诊断和病史匹配。

| patient_config.yaml | 字段 | 用途 |
| --- | --- | --- |
| identity | age_band | 年龄段 |
| identity | sex | 性别 |
| identity | timezone | 时区 |
| pe | height_cm | 身高厘米 |
| pe | weight_kg | 体重千克 |
| pe | vision_left | 左眼视力 |
| pe | vision_right | 右眼视力 |
| pe | hearing_left | 左耳听力 |
| pe | hearing_right | 右耳听力 |
| pe | left_upper_muscle_strength | 左上肢肌力 |
| pe | right_upper_muscle_strength | 右上肢肌力 |
| pe | left_lower_muscle_strength | 左下肢肌力 |
| pe | right_lower_muscle_strength | 右下肢肌力 |
| pe | skin | 皮肤 |
| pe | pe_other | 其他体格情况 |
| history | past_history | 既往史 |
| history | personal_history | 个人史 |
| history | disclosed_symptoms | 既往对话中提到的症状 |
| history | past_meds | 既往用药 |
| history | surgery | 手术史 |
| history | major_disease_treatment | 重大疾病与治疗史 |
| current | chief_complaint | 近期情况 |
| current | recent_meds | 近期用药 |
| current | allergies | 过敏史 |
| current | diagnosis_anchor | 医疗机构已给诊断 |
| investigations | laboratory | 实验室检查 |
| investigations | imaging | 影像检查 |
| investigations | ancillary | 辅助检查 |
| investigations | pathology | 病理检查 |
| trackers | glucose_log | always  |
| trackers | bp_log | always  |
| trackers | dyspnea_cough_sputum_log | spectrum copd |
| trackers | angina_log | spectrum coronary_artery_disease |
| trackers | ejaculation_time_log | spectrum premature_ejaculation |
| trackers | erection_log | spectrum erectile_dysfunction |
| trackers | intercourse_log | spectrum erectile_dysfunction, premature_ejaculation, male_infertility |

## 本地文件

相对于数据目录 `users/<user_id>/`，下表列出档案与会话的主要文件。会话目录为 `sessions/<session_id>/`。

| 位置 | 文件 | 内容 |
|---|---|---|
| 账号目录 | `health.json`、`health_log.jsonl` | 固定档案、变更记录，均加密保存 |
| 账号目录 | `debug/history.sqlite3` | 诊断记录 |
| 会话目录 | `ledger.jsonl`、`chain_log.jsonl` | 问答与执行事件、链路记录 |
| 会话目录 | `session_page.json` | `portrait` 存会话槽位，另有召回结果和周期对照计数 |
| 会话目录 | `dialog_summary.json` | 摘要与已覆盖的对话进度 |

## 画像链槽位

原话、可用的个人资料和上轮画像共同提供事实。画像链不检索教材。 [查看槽位图](assets/portrait-slots.svg)

本轮没有新事实时，`keep` 沿用上轮内容。材料缺失时写“未提供”，不要改成否认。画像槽的 `evidence_ids` 为空。

| 槽位 | 记录内容 | 证据编号要求 |
|---|---|---|
| `presentation.main_symptoms` | 本人描述的主要症状 | — |
| `presentation.contradictions` | 原话中相互矛盾的描述 | — |
| `presentation.accompanying_symptoms` | 伴随出现的其他症状 | — |
| `presentation.current_status` | 目前状态及时间限定 | — |
| `treatment.current_plan` | 当前治疗方案 | — |
| `treatment.previous_treatment` | 此前接受过的治疗 | — |
| `treatment.treatment_effect` | 本人报告的治疗效果 | — |
| `treatment.drug_review` | 近期用药原行及明确的停药等变化 | — |
| `drug_mention.names` | 近期用药及本轮识别出的药名集合 | — |
| `investigation_view.findings` | 材料中已有的检查发现 | — |
| `investigation_view.trends` | 多次检查反映的变化趋势 | — |
| `history_view.past` | 材料提供的既往病史 | — |

## 医学链槽位

使用本轮画像和可见证据。下列顺序对应分步分析，不代表每轮都会重填全部槽位。 [查看槽位图](assets/medical-slots.svg)

下表的 ID 指本轮可见证据编号。标有 set_id 的两项还需包含说明书编号。规则适用于正常填入的内容，程序指定的跳过文本另行处理。字段名 `clinical.drug_indentity` 保留项目的实际拼写。

| 槽位 | 记录内容 | 证据编号要求 |
|---|---|---|
| `mechanism.symptoms` | 从症状定位可能的病理生理起点 | ID |
| `mechanism.system` | 涉及的器官或系统 | ID |
| `mechanism.process` | 连接表现的变化过程 | ID |
| `mechanism.basis` | 解释机制的基础医学依据 | ID |
| `diagnosis.primary` | 主要工作假设，仍需医师确认 | ID |
| `diagnosis.differential` | 需要鉴别的其他解释 | ID |
| `diagnosis.suspected` | 仍待核实的可能性 | — |
| `diagnosis.review_notes` | 复核发现与疑点 | — |
| `clinical.drug_indentity` | 逐药核对药品身份 | — |
| `clinical.drug_info` | 说明书六段及缺失项 | set_id |
| `clinical.drug_guide` | 结合说明书解释原因 | set_id |
| `clinical.guideline_treatment` | 适用的指南治疗原则 | ID |
| `clinical.frontier` | 前沿研究及证据局限 | ID |
| `summary.self_review` | 汇总前检查并提出修正 | — |
| `summary.disease_principle` | 综合全链解释疾病原理 | ID |
| `summary.judgment` | 结合证据形成的综合判断 | — |
| `summary.final_summary` | 交给主循环的回答材料 | — |
| `summary.if_next` | 下一条需要追问的个人事实 | — |

---

[项目词典](14-glossary.md) · [工具与命令](16-tool-reference.md)
