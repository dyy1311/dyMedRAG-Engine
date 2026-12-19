# 05 · Health records

[中文](../zh/05-health-records.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Edit the fixed record in 健康档案. Temporary profiles affect selected context. Check allergies, habits and past conditions separately. Compare chat proposals with current values, select items and confirm. Cancelling remaining items leaves committed changes intact. Reload and reconcile stale forms.

The login password and recovery phrase serve different purposes. Protect passphrase.txt in the user directory. Export uses that phrase. The bundle in exports/ contains the record and change log. Sessions remain separate. Preview before importing and recheck after changing the file or phrase. Confirmation replaces the current record and log. Success consumes the bundle. Back it up first. Registration with import issues a new phrase.

After interruption check the record and change log in the UI. Keep .health.pending and .health.feedback-* for recovery of health.json and health_log.jsonl. If saved but unacknowledged, reconcile feedback only. The original session also checks before its next question. Pending proposals are lost on restart. Back up before account deletion.

---

[Accounts, chat and Pixel clinic](04-accounts-and-chat.md) · [Library setup and skills](06-library-setup.md)
