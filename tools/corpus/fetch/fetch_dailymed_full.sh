#!/usr/bin/env bash
# DailyMed SPL 下载脚本（Ubuntu/Linux）
#
# 用途：
#   1) full    - 拉处方药全量基线（约 18GB，建议一晚跑完）
#   2) daily   - 拉当日增量包（放进 cron 就是"知识库保鲜"）
#   3) weekly  - 拉周对账包
#   4) monthly - 拉月对账包
#
# 依赖：curl（或 wget）、unzip。
# 源：NLM 官方 HTTPS（S3+CloudFront）https://dailymed-data.nlm.nih.gov/public-release-files/
# curl 用 -C - --noproxy '*'，不走 HTTP 代理、不要套国内 TUN。
# 卡死判定保留 --speed-limit 1024 --speed-time 60，触发后重试。
#
# 用法：
#   ./fetch_dailymed_full.sh full /data/medirag/corpus/pharmacology/spl
#   ./fetch_dailymed_full.sh daily /data/medirag/corpus/pharmacology/spl
#   ./fetch_dailymed_full.sh daily ./corpus/raw/l2_spl/spl 11112026
#
set -euo pipefail

BASE="https://dailymed-data.nlm.nih.gov/public-release-files"
MODE="${1:-daily}"
# G 批次 Phase 2 后默认已切换为 ./corpus/raw/l2_spl/spl（七态结构）
DEST="${2:-./corpus/raw/l2_spl/spl}"
LOG="${DEST}/_download.log"

mkdir -p "$DEST"

# 循环断点续传：官方 HTTPS 偶发断流，单次 curl 不可靠；--noproxy 避免走国内代理/TUN
fetch() {
    local url="$1" out="$2"
    for i in $(seq 1 30); do
        curl -sL -C - --noproxy '*' --speed-limit 1024 --speed-time 60 -o "$out" "$url"
        rc=$?
        if [ "$rc" -eq 0 ]; then echo "done: $(basename "$out")" | tee -a "$LOG"; return 0; fi
        if [ "$rc" -eq 33 ] || [ "$rc" -eq 36 ]; then
            echo "already complete: $(basename "$out")" | tee -a "$LOG"; return 0
        fi
        echo "attempt $i rc=$rc size=$(stat -c %s "$out" 2>/dev/null)" | tee -a "$LOG"
        sleep 5
    done
    echo "FAILED after retries: $url" | tee -a "$LOG"
    return 1
}

# 日包文件名是 MMDDYYYY（字段契约），不要改成 YYYYMMDD
today() { date +%m%d%Y; }

case "$MODE" in
    full)
        echo "[$(today)] start full baseline" | tee -a "$LOG"
        for n in 1 2 3 4 5 6; do
            fetch "${BASE}/dm_spl_release_human_rx_part${n}.zip" "${DEST}/dm_spl_release_human_rx_part${n}.zip"
        done
        echo "如需 OTC 全量（35GB），自行追加：for n in {1..12}; do fetch ${BASE}/dm_spl_release_human_otc_part\$n.zip ...; done"
        ;;
    daily)
        # 第 3 参数可指定包日期（MMDDYYYY，默认今天）——当天包未发布时可抓最近已发布日包
        D="${3:-$(today)}"
        echo "[$(today)] start daily update $D" | tee -a "$LOG"
        fetch "${BASE}/dm_spl_daily_update_${D}.zip" "${DEST}/dm_spl_daily_update_${D}.zip"
        ;;
    weekly)
        echo "周包名随发布变动，先列目录确认：" | tee -a "$LOG"
        curl -s --noproxy '*' "$BASE/" | grep -oE 'dm_spl_weekly_update[^ ]*\.zip' | tail -n 3
        ;;
    monthly)
        echo "月包名随发布变动，先列目录确认：" | tee -a "$LOG"
        curl -s --noproxy '*' "$BASE/" | grep -oE 'dm_spl_monthly_update[^ ]*\.zip' | tail -n 3
        ;;
    *)
        echo "usage: $0 {full|daily|weekly|monthly} <dest_dir>"
        exit 2
        ;;
esac

echo "--- finished $(today) ---" | tee -a "$LOG"

# 提示：下一步是把 zip 解两层，交给 SPL 解析器
echo "下一步示例："
echo "  cd $DEST"
echo "  python3 tools/corpus/parse/parse_spl_v2.py <zip> <out_jsonl_dir>"
