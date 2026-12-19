# 13 · Troubleshooting and diagnostics

[中文](../zh/13-troubleshooting.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

**Page will not open**  Check the three backend ports, proxy config and frontend terminal. Leave unknown processes alone. Restart only your services. The user process starts at login. Restart this checkout’s Vite and reload if debugging is blank.

**Library unavailable or 424**  Check /readyz, sparse.sqlite, stopwords.txt, enabled dictionaries and paths. Bypass proxies for loopback. Retry chapter 10 after recovery. Distinguish outages from empty results. For 401 or 429 check credentials, access and limits before retrying individual steps.

**Uncertain receipt after 200**  Record parse status, session changes, row counts and proposal state. Check the session and record log before resending. For 412 recheck the active user and session. Stopping or forcing exit can discard pending changes.

**Diagnostics**  Open /lab for the console or /debug for the current session in another tab. Refresh call history and include failed and cancelled steps. Raw content and retrieval details require prior authorization and may be sensitive. Avoid sharing traces or screenshots. All seven named demo profiles start empty.

Signed-in board, job, run and cancel requests require the page account in X-MediRAG-User. Event streams use page_user. If a previous tab receives 403 after switching accounts, close it and reopen /debug from the current account. On shared machines close tabs displaying personal information before switching.

---

[Updates, migration and rollback](12-maintenance.md) · [Project glossary](14-glossary.md)
