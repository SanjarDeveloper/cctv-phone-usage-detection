#!/usr/bin/env bash
# Controlled hardware-fit trial on egox for the CPU chat model. RUN ONLY AFTER APPROVAL.
#
# Phases (default): baseline 300 s (no chat) -> chat 300 s (bounded synthetic load) -> recovery 120 s.
# Samples every 2 s: CPU (vmstat us/sy/id/wa), MemAvailable, swap-in/out (si/so), GPU memory per process,
# and detection health from the console (/health, needs a READ-ONLY machine key in $NUMENOR_KEY - its
# creation is a separate approval) -> fps per camera, frame age p50, verifier result age p50/p90.
# ABORTS chat (stops numenor-llm) when: MemAvailable < 2500 MiB, swap-in > 50 pages/s for 20 s, or
# detection fps drops > 10 % below baseline for 20 s. Only synthetic questions are sent.
set -uo pipefail
BASE=${BASE:-300}; CHAT=${CHAT:-300}; REC=${REC:-120}
OUT=${OUT:-/media/egox/42/NUMENOR_LLM/trial_$(date +%Y%m%d_%H%M)}
KEYFILE=/media/egox/42/NUMENOR_LLM/run/api_key
PROJ=/media/egox/42/PHONEWATCH_DS
mkdir -p "$OUT"

health() {
  [ -n "${NUMENOR_KEY:-}" ] || { echo '{}'; return; }
  curl -s -m 2 -H "Authorization: Bearer $NUMENOR_KEY" http://127.0.0.1:8020/health | python3 -c '
import json,sys
try: h=json.load(sys.stdin)
except Exception: print("{}"); sys.exit()
cams={c["name"]:c["fps"] for c in h["video"]["cameras"]}
fa=h["video"].get("frame_age_ms") or {}; ra=h["verification"].get("result_age_ms") or {}
print(json.dumps({"fps":cams,"frame_age_p50":fa.get("p50"),"verify_p50":ra.get("p50"),"verify_p90":ra.get("p90")}))'
}

sample() {   # phase label -> one JSON line
  local v m g
  v=$(vmstat 1 2 | tail -1)
  m=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
  g=$(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits 2>/dev/null | tr '\n' ';')
  local llm_gpu="none"
  pgrep -f llama-server >/dev/null && nvidia-smi --query-compute-apps=pid --format=csv,noheader | grep -qx "$(pgrep -f llama-server | head -1)" && llm_gpu="ALLOCATED"
  echo "{\"t\":$(date +%s),\"phase\":\"$1\",\"us\":$(echo $v|awk '{print $13}'),\"sy\":$(echo $v|awk '{print $14}'),\"id\":$(echo $v|awk '{print $15}'),\"wa\":$(echo $v|awk '{print $16}'),\"si\":$(echo $v|awk '{print $7}'),\"so\":$(echo $v|awk '{print $8}'),\"mem_avail_mb\":$m,\"gpu\":\"$g\",\"llm_gpu\":\"$llm_gpu\",\"det\":$(health)}"
}

run_phase() {   # name seconds
  local end=$(( $(date +%s) + $2 ))
  while [ "$(date +%s)" -lt "$end" ]; do sample "$1" >> "$OUT/samples.jsonl"; sleep 1; done
}

echo "baseline ${BASE}s"; run_phase baseline "$BASE"
BASE_FPS=$(python3 - "$OUT/samples.jsonl" <<'EOF'
import json,sys,statistics
f=[sum(json.loads(l)["det"].get("fps",{}).values() or [0]) for l in open(sys.argv[1])]
print(round(statistics.median(f),2) if f else 0)
EOF
)
echo "baseline total fps: $BASE_FPS"
systemctl --user start numenor-llm; sleep 15
( cd "$PROJ" && python3 scripts/llm_load.py --key-file "$KEYFILE" --requests 1000 --concurrency 1 --narrate \
    --json "$OUT/chat.json" > "$OUT/chat.log" 2>&1 ) & LOAD=$!
end=$(( $(date +%s) + CHAT )); bad=0
while [ "$(date +%s)" -lt "$end" ]; do
  s=$(sample chat); echo "$s" >> "$OUT/samples.jsonl"
  verdict=$(echo "$s" | python3 -c "
import json,sys; s=json.load(sys.stdin); base=float('$BASE_FPS' or 0)
fps=sum(s['det'].get('fps',{}).values() or [0])
bad = s['mem_avail_mb']<2500 or s['si']>50 or (base>0 and s['det'] and fps<0.9*base) or s['llm_gpu']!='none'
print('bad' if bad else 'ok')")
  if [ "$verdict" = bad ]; then bad=$((bad+1)); else bad=0; fi
  if [ $bad -ge 10 ]; then echo "ABORT: unsafe headroom / detection degradation for 20 s" | tee "$OUT/ABORTED"; break; fi
  sleep 1
done
kill $LOAD 2>/dev/null; systemctl --user stop numenor-llm
echo "recovery ${REC}s"; run_phase recovery "$REC"
echo "results in $OUT (samples.jsonl, chat.json, chat.log)"
