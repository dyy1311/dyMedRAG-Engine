import { useMemo, useState, type Dispatch, type SetStateAction } from "react";

import { fetchUserSession, UserRequestError, type ArchiveItem, type UserSessionView } from "@/api/userSession";

/** 提交接口按标签写入，记录类字段可以包含多条记录。 */
function groupRecords(items: ArchiveItem[], committed: string[]) {
  const groups = new Map<string, ArchiveItem[]>();
  for (const item of items) {
    const rows = groups.get(item.label);
    if (rows) rows.push(item);
    else groups.set(item.label, [item]);
  }
  return Array.from(groups, ([label, rows]) => ({
    label,
    committed: committed.includes(label),
    grouped: rows.length > 1,
    before: [...new Set(rows.map((row) => row.before))].join("\n"),
    after: rows.map((row) => row.after),
  }));
}

/** 重连同一份提案时保留编辑。换人、换会话或重新提案时需要重新确认。 */
export function useArchiveDraft(
  session: UserSessionView | null,
  setSession: Dispatch<SetStateAction<UserSessionView | null>>,
) {
  const items = session?.archive_confirm.items;
  const committed = session?.archive_confirm.committed_labels;
  const archiveItems = useMemo(() => groupRecords(items ?? [], committed ?? []), [items, committed]);
  const selectable = archiveItems.filter((item) => !item.committed).map((item) => item.label);
  const needsNote = Boolean(committed?.length);

  async function refreshConfirm(reason: unknown) {
    if (reason instanceof UserRequestError && reason.status === 412) return;
    if (!session?.turn_scope) return;
    // 错误提示由调用方保留。只同步原会话的确认区，不覆盖较晚的视图或用户选项。
    const view = await fetchUserSession().catch(() => null);
    if (!view || view.user_id !== session.user_id || view.session_id !== session.session_id ||
        view.turn_scope !== session.turn_scope) return;
    setSession((current) => current === session ? {
      ...current, archive_confirm: view.archive_confirm, archive_status: view.archive_status,
    } : current);
  }
  const proposal = JSON.stringify([
    session?.user_id,
    session?.session_id,
    session?.archive_confirm,
  ]);
  const [lastProposal, setLastProposal] = useState(proposal);
  const [archiveChecked, setArchiveChecked] = useState<string[]>([]);
  const [archiveCustom, setArchiveCustom] = useState("");
  if (proposal !== lastProposal) {
    setLastProposal(proposal);
    setArchiveChecked([]);
    setArchiveCustom("");
  }
  function toggleAll() {
    setArchiveChecked((prev) => (prev.length === selectable.length ? [] : selectable));
  }

  function toggleArchive(label: string) {
    setArchiveChecked((prev) =>
      prev.includes(label) ? prev.filter((item) => item !== label) : [...prev, label],
    );
  }

  return {
    archiveItems, archiveChecked, toggleAll, toggleArchive, archiveCustom, setArchiveCustom,
    selectableCount: selectable.length, needsNote, refreshConfirm,
  };
}
