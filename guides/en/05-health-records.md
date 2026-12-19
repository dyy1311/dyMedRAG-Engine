# 05 · Health records

[中文](../zh/05-health-records.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

**How do I know whether something I said in chat was saved to my record?** Open **Health archive** and check the field and change log. A chat can remember what you said while the proposed change still awaits your approval.

[Enlarge figure 1 · Record changes](assets/record-flow.svg) · [Figure 2 · Fields and logs](assets/record-slots.svg) · [Figure 3 · Local files](assets/local-storage.svg)

## 1　What does a conversation save?

![The app records the conversation separately from the fixed record. Only approved chat proposals update the record.](assets/record-flow.svg)

Consider the request “Record my pollen allergy. What are the contraindications for drug A?” A is a synthetic drug name.

- **Before asking**, check the account and profile selection. The fixed record is available across chats. A custom profile form stays in memory, but the chat can still store messages, summaries and facts derived from it. Choosing **Do not load personal archive** leaves earlier history in place. Start a new empty session and check the profile before discussing someone else.
- **After the reply**, look for a proposed allergy entry. Compare the old and new values, select the entry, leave the edit box blank and click **Confirm**. Revision instructions produce a new draft for approval. Cancelling pending entries leaves saved changes intact. Asking about A alone does not establish recent use.
- **To edit the record directly**, open **Health archive**, review the fields and click **Save**. If someone has updated the record elsewhere, reload and reconcile the changes before saving.

A custom profile pauses periodic comparisons. The counter resets when you switch back. An explicit request to update your own record can still lead to a proposal. Check whose information it contains before confirming. [Record change diagram](assets/archive-flow.svg) · [When comparisons run](11-agent-and-modes.md)

## 2　How do record fields differ from session slots?

![The record has 29 fields in five groups. Blood glucose and blood pressure logs are always available. Five other logs depend on recorded diagnoses and history.](assets/record-slots.svg)

A slot holds one kind of information. The same drug name can have different meanings depending on where it appears.

| Location | What does it tell you? |
|---|---|
| [Fixed record fields](15-field-reference.md#fixed-record-fields) | What has been saved under recent medicines in `current.recent_meds`? Allergies have a separate field, `current.allergies`. |
| [12 portrait slots](assets/portrait-slots.svg) | What did the person report taking? `treatment.drug_review` tracks reported use. `drug_mention.names` can also include drugs mentioned only in a question. |
| [15 core medical slots and 3 drug slots](assets/medical-slots.svg) | What can the evidence explain? When needed, the drug branch checks identity, safety sections and supporting evidence. A working hypothesis never automatically becomes a diagnosis in the fixed record. |

Saving a record change requires a valid time zone. The form supplies a default. Leave unknown facts blank. The app checks `current.diagnosis_anchor` and `history` to decide which specialty logs to show. Mentioning a condition in a question alone does not open a log. Saving the form preserves hidden logs.

## 3　Where are the files and what does an export include?

![Each account has a record, log and session folders. Keys and exports are separate. An export includes only the record and change log.](assets/local-storage.svg)

**Local files** live on the computer running the service. The default is `~/.local/share/medirag`. If you set `XDG_DATA_HOME`, look under its `medirag/` directory. Each account’s `health.json` and `health_log.jsonl` are encrypted. Session files can contain messages and health details in plain text. Protect the entire directory, including `users/keys.json` and each account’s `passphrase.txt`.

**Cloud requests** may include messages, health information and source excerpts. The outbound field check `runtime.audit.enforce_cloud_fields` defaults to off. Enabling it still leaves identifying details in free text. [Configuration and privacy](03-configuration.md)

**Export and import** use the recovery passphrase. The login password serves a separate purpose. The encrypted bundle in `exports/` contains only the fixed record and its change log. Chats and diagnostics stay separate. Back up the bundle before previewing an import. Repeat the preview if you change the file or phrase. Confirming replaces the record and log, keeps existing sessions and deletes the selected bundle on success. Import during registration gives the new account a new passphrase.

**After an interruption**, check the record and change log first. If the status says **Submitted, awaiting conversation update**, choose **Update conversation** to avoid resubmitting. The original session also checks before the next question. Keep `.health.pending` and `.health.feedback-*` for recovery. Restarting the service loses unconfirmed proposals. Back up before deleting an account.

---

[Accounts, chat and Pixel clinic](04-accounts-and-chat.md) · [Library setup and skills](06-library-setup.md)
