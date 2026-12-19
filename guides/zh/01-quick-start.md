# 01 · 首次运行

[English](../en/01-quick-start.md) · [目录](README.md) · [MediRAG](../../README.md)

在 Linux 的 Bash 中，从新克隆根目录执行。需要 Python 3.12（含 SQLite FTS5、venv）、Node.js 22 和 pnpm 10。使用独立系统账号或空的 XDG_DATA_HOME，避免打开已有档案。

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
pnpm --dir web install --frozen-lockfile
pnpm --dir web build
```

先启动空网页，无需密钥。以下三条命令各用一个终端，在同一个工程根目录执行。保持相同的 HOME 和 XDG_DATA_HOME，先设置 NO_PROXY。第三条使用编译后的文件。

```bash
NO_PROXY=127.0.0.1,localhost .venv/bin/python tools/frontend/server.py
NO_PROXY=127.0.0.1,localhost .venv/bin/python tools/frontend/login_shell.py
pnpm --dir web preview --port 4173 --strictPort
```

打开 http://127.0.0.1:4173/home 。空名单会自动展开表单。建立一个测试用户，保存恢复口令，点“进入”。试开健康档案再退出。资料未就绪时问答可能失败，按第 06 章继续。退出账号后用 Ctrl+C 停止各终端。

首次启动无需 `demos/` 目录。调试服务仅在选用演示身份时初始化对应档案，缺少样例时使用空档案。已有档案会保留，演示身份不会出现在注册用户列表。

开发时可在激活的 venv 下执行 bash run.sh。需要 ss、/proc、setsid 和 pnpm，未激活 venv 时查找 Conda agent。它会重启本目录开发服务，使用 Vite 打印的地址。手工启动和脚本二选一。

---

[系统架构](02-architecture.md)
