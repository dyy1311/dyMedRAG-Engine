#!/usr/bin/env bash
# Start local services / 启动本机服务
# 用户服务在运行时请先在网页退出。检查三个端口后才可重启本目录的开发服务。
# 在仓库根执行：bash run.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
CFG="$ROOT/tools/frontend/frontend_config.yaml"
LOG="/tmp/medirag-run"

read_port() {
  local key="$1"
  local line
  line="$(grep -E "^${key}:[[:space:]]*[0-9]+[[:space:]]*$" "$CFG" | head -n 1 || true)"
  if [[ -z "$line" ]]; then
    echo "frontend_config.yaml 缺 ${key}" >&2
    exit 1
  fi
  echo "$line" | awk '{print $2}'
}

# 端口有监听但无 PID 时不能当成空闲。只接受本脚本直接拉起的 Python 入口。
service_pid() {
  local port="$1" entry="$2" listing pid
  local -a argv
  if ! listing="$(ss -Hltnp "sport = :$port")"; then
    echo "无法检查端口 $port，请检查 ss 和本机权限" >&2
    return 1
  fi
  [[ -n "$listing" ]] || return 0
  if [[ -z "$entry" ]]; then
    echo "用户端口 $port 正在使用，请先在网页退出账号，或检查端口占用" >&2
    return 1
  fi
  if [[ "$listing" != *$'\n'* && "$listing" =~ pid=([0-9]+) && "$listing" != *pid=*pid=* ]]; then
    pid="${BASH_REMATCH[1]}"
    if mapfile -d '' -t argv < "/proc/$pid/cmdline" &&
       [[ "${#argv[@]}" == 2 && "${argv[0]}" == "$PY" && "${argv[1]}" == "$ROOT/tools/frontend/$entry" ]]; then
      echo "$pid"
      return 0
    fi
  fi
  echo "端口 $port 已占用，无法确认是本目录启动的 $entry，保留原进程" >&2
  return 1
}

stop_service() {
  local pid="$1" name="$2"
  [[ -n "$pid" ]] || return 0
  echo "停 $name  进程 $pid"
  kill "$pid"
  for _ in $(seq 1 50); do
    if ! kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    sleep 0.1
  done
  echo "$name 尚未退出，请检查进程 $pid" >&2
  exit 1
}

stop_dev() {
  local dir pid cwd cmd
  local found=0
  shopt -s nullglob
  for dir in /proc/[0-9]*; do
    pid="${dir##*/}"
    cwd="$(readlink -f "$dir/cwd" 2>/dev/null || true)"
    if [[ "$cwd" != "$ROOT/web" ]]; then
      continue
    fi
    cmd="$(tr '\0' ' ' < "$dir/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *bin/vite.js*|*bin/vite\ *|*"pnpm dev"*|*"pnpm run dev"*) ;;
      *) continue ;;
    esac
    echo "停网页 dev  进程 $pid  $cmd"
    kill "$pid" 2>/dev/null || true
    found=1
  done
  shopt -u nullglob
  if [[ "$found" -eq 0 ]]; then
    echo "网页 dev 没有在跑"
    return 0
  fi
  sleep 0.4
  shopt -s nullglob
  for dir in /proc/[0-9]*; do
    pid="${dir##*/}"
    cwd="$(readlink -f "$dir/cwd" 2>/dev/null || true)"
    if [[ "$cwd" != "$ROOT/web" ]]; then
      continue
    fi
    cmd="$(tr '\0' ' ' < "$dir/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *bin/vite.js*|*bin/vite\ *|*"pnpm dev"*|*"pnpm run dev"*) ;;
      *) continue ;;
    esac
    kill -9 "$pid" 2>/dev/null || true
  done
  shopt -u nullglob
}

wait_port() {
  local port="$1"
  local name="$2"
  local logfile="$3"
  local pid
  for _ in $(seq 1 150); do
    pid="$(service_pid "$port" "$4")"
    if [[ "$pid" == "$5" ]]; then
      echo "$name 已在听 $port"
      return 0
    fi
    sleep 0.2
  done
  echo "$name 没有在 $port 起来。日志：" >&2
  tail -n 40 "$logfile" >&2 || true
  exit 1
}

agent_python() {
  local base
  if [[ -n "${VIRTUAL_ENV:-}" ]]; then
    if [[ ! -x "$VIRTUAL_ENV/bin/python" ]]; then
      echo "已激活的虚拟环境缺少 bin/python" >&2
      exit 1
    fi
    echo "$VIRTUAL_ENV/bin/python"
    return
  fi
  if ! command -v conda >/dev/null 2>&1; then
    echo "找不到 conda，没法进入 agent 环境" >&2
    exit 1
  fi
  base="$(conda info --base)"
  if [[ ! -x "$base/envs/agent/bin/python" ]]; then
    echo "没有 agent 环境：$base/envs/agent/bin/python" >&2
    exit 1
  fi
  echo "$base/envs/agent/bin/python"
}

if [[ ! -f "$CFG" ]]; then
  echo "缺少 $CFG" >&2
  exit 1
fi
if ! command -v pnpm >/dev/null 2>&1; then
  echo "找不到 pnpm" >&2
  exit 1
fi

PORT="$(read_port port)"
SHELL_PORT="$(read_port shell_port)"
USER_PORT="$(read_port user_port)"
PY="$(agent_python)"

service_pid "$USER_PORT" ""
shell_pid="$(service_pid "$SHELL_PORT" login_shell.py)"
debug_pid="$(service_pid "$PORT" server.py)"
stop_service "$shell_pid" "登录壳"
stop_service "$debug_pid" "调试服务"
stop_dev

mkdir -p "$LOG"
echo "用 $PY 拉起"

: > "$LOG/server.log"
setsid "$PY" "$ROOT/tools/frontend/server.py" >>"$LOG/server.log" 2>&1 </dev/null &
echo $! > "$LOG/server.pid"
wait_port "$PORT" "调试服务" "$LOG/server.log" server.py "$!"

: > "$LOG/login-shell.log"
setsid "$PY" "$ROOT/tools/frontend/login_shell.py" >>"$LOG/login-shell.log" 2>&1 </dev/null &
echo $! > "$LOG/login-shell.pid"
wait_port "$SHELL_PORT" "登录壳" "$LOG/login-shell.log" login_shell.py "$!"

: > "$LOG/dev.log"
(
  cd "$ROOT/web"
  setsid pnpm dev >>"$LOG/dev.log" 2>&1 </dev/null &
  echo $! > "$LOG/dev.pid"
)
ready=0
for _ in $(seq 1 150); do
  if grep -q "Local:" "$LOG/dev.log" 2>/dev/null; then
    ready=1
    break
  fi
  if [[ -f "$LOG/dev.pid" ]] && ! kill -0 "$(cat "$LOG/dev.pid")" 2>/dev/null; then
    echo "网页 dev 退出了。日志：" >&2
    tail -n 40 "$LOG/dev.log" >&2 || true
    exit 1
  fi
  sleep 0.2
done
if [[ "$ready" -ne 1 ]]; then
  echo "网页 dev 没有打印地址。日志：" >&2
  tail -n 40 "$LOG/dev.log" >&2 || true
  exit 1
fi

echo "已拉起"
echo "调试服务  http://127.0.0.1:${PORT}"
echo "登录壳    http://127.0.0.1:${SHELL_PORT}"
grep "Local:" "$LOG/dev.log" | head -n 1
echo "日志在 $LOG"
