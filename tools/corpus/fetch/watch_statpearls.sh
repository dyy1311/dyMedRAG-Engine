#!/usr/bin/env bash
# watch_statpearls.sh — StatPearls 抓取看门狗
# 策略：崩溃/网络失败（exit 1/3）→ 300 秒后自动重启续传；
#       验证码熔断（exit 2）→ 停机等人工；连续 5 轮无新产出 → 放弃防空转。
set -u
cd "$(dirname "$0")/../../.."
TOTAL=10144
fails=0
while [ "$fails" -lt 5 ]; do
  n=$(ls corpus/statpearls/NBK*.txt 2>/dev/null | wc -l)
  if [ "$n" -ge "$TOTAL" ]; then echo "[watchdog] 全量完成（$n 篇）"; break; fi
  node tools/corpus/fetch/fetch_statpearls.mjs --auto
  rc=$?
  if [ "$rc" -eq 2 ]; then
    echo "[watchdog] 验证码熔断（退出码 2）。人工处理：tmux attach 后 Ctrl+C 退出本看门狗，"
    echo "            跑 node tools/corpus/fetch/fetch_statpearls.mjs 点一次验证码，再重启看门狗。"
    break
  fi
  n2=$(ls corpus/statpearls/NBK*.txt 2>/dev/null | wc -l)
  if [ "$n2" -le "$n" ]; then fails=$((fails+1)); else fails=0; fi
  echo "[watchdog] 进度 $n2/$TOTAL ｜ 无进展计数 $fails/5 ｜ 300 秒后自动重启"
  sleep 300
done
echo "[watchdog] 退出"
