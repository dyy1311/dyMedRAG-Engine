# 01 · Quick start

[中文](../zh/01-quick-start.md) · [Guides](README.md) · [MediRAG](../../README.en.md)

Use Bash on Linux from a fresh checkout. Install Python 3.12 with SQLite FTS5 and venv, Node.js 22 and pnpm 10. Start with a separate OS account or empty XDG_DATA_HOME to avoid opening existing records.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
```

The empty interface needs no keys. Use one terminal per command below in the same checkout with identical HOME and XDG_DATA_HOME. Set NO_PROXY first. The third command serves the production build.

```bash
NO_PROXY=127.0.0.1,localhost .venv/bin/python tools/frontend/server.py
NO_PROXY=127.0.0.1,localhost .venv/bin/python tools/frontend/login_shell.py
pnpm --dir web preview --port 4173 --strictPort
```

Open http://127.0.0.1:4173/home . An empty list opens the form. Create a test account, save the recovery phrase, click 进入 (Enter), visit 健康档案 (Health records), then sign out. Questions may fail until you complete chapter 06. Use Ctrl+C in each terminal after sign-out.

Startup requires no `demos/` directory. The debug service initializes a demo record only when you select that identity. It preserves existing records and starts with an empty record if no sample is available. Demo identities stay off the sign-in list.

For development, activate the venv and run bash run.sh with ss, /proc, setsid and pnpm available. Without a venv it looks for Conda agent. It restarts development processes for this checkout. Open the URL Vite prints. Use one startup method at a time.

---

[Architecture](02-architecture.md)
