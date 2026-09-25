#!/usr/bin/env bash
# egox CPU trial of the tool-calling assistant model, SIDE BY SIDE with production (numenor-llm on :8766 untouched).
# A second llama-server runs on 127.0.0.1:8767 as a transient capped unit; the eval load is driven from the laptop
# through a localhost ssh tunnel. Phases: baseline -> chat (until $OUT/STOP or CHAT s) -> recovery.
# Guard: stops the trial server if MemAvailable < 2500 MiB or swap-in > 50/s for 10 samples, or it appears on the GPU.
#   MODEL=Qwen3.5-4B-Q4_K_M.gguf MEMMAX=6000M THREADS=3 bash trial_agent.sh
set -uo pipefail
MODEL=${MODEL:?model file in NUMENOR_LLM/models}; MEMMAX=${MEMMAX:-6000M}; THREADS=${THREADS:-3}
BASE=${BASE:-120}; CHAT=${CHAT:-5400}; REC=${REC:-90}
R=/media/egox/42/NUMENOR_LLM
OUT=$R/trial_agent_$(date +%Y%m%d_%H%M); mkdir -p "$OUT"; ln -sfn "$OUT" $R/trial_latest
echo "model=$MODEL memmax=$MEMMAX threads=$THREADS" > "$OUT/params.txt"
N=0
sample() {
  local v m g lg="none" c="" s=""
  v=$(vmstat 1 2 | tail -1); m=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
  g=$(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits | tr '\n' ';' | tr -d ' ')
  gu=$(nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits | tr -d ' ')
  P=$(pgrep -f "port 8767" | head -1)
  [ -n "$P" ] && echo "$g" | grep -q "^$P,\|;$P," && lg="ALLOCATED"
  lr=0; [ -n "$P" ] && lr=$(( $(awk '/VmRSS/ {print $2}' /proc/$P/status 2>/dev/null || echo 0) / 1024 ))
  if [ $((N % 5)) -eq 0 ]; then
    c=$(docker stats --no-stream --format '{{.CPUPerc}}' phonewatch-ds | tr -d '%')
    s=$(docker exec phonewatch-ds python3 -c "import sqlite3;d=sqlite3.connect('file:/app/data/phonewatch_ds.db?mode=ro',uri=True);print(d.execute('select count(*) from samples').fetchone()[0])" 2>/dev/null)
  fi
  N=$((N+1))
  echo "{\"t\":$(date +%s),\"phase\":\"$1\",\"us\":$(echo $v|awk '{print $13}'),\"sy\":$(echo $v|awk '{print $14}'),\"id\":$(echo $v|awk '{print $15}'),\"wa\":$(echo $v|awk '{print $16}'),\"si\":$(echo $v|awk '{print $7}'),\"so\":$(echo $v|awk '{print $8}'),\"mem_avail_mb\":$m,\"gpu_util\":\"$gu\",\"llm_gpu\":\"$lg\",\"llm_rss_mb\":$lr,\"ds_cpu\":\"$c\",\"vlm_samples\":\"$s\"}"
}
phase() { local end=$(( $(date +%s) + $2 )); while [ "$(date +%s)" -lt "$end" ]; do sample "$1" >> "$OUT/samples.jsonl"; sleep 1; done; }

echo baseline > "$OUT/PHASE"; phase baseline "$BASE"
# same ceilings style as production; MemoryMax raised for the larger model (that is what the trial measures)
systemd-run --user --unit=numenor-llm-test --collect -p MemoryMax=$MEMMAX -p MemorySwapMax=0 \
  -p CPUQuota=$((THREADS * 100))% -p CPUWeight=20 -p Nice=10 -p IOWeight=20 \
  --setenv=CUDA_VISIBLE_DEVICES= --setenv=GGML_CUDA_DISABLE=1 \
  $R/llama-server --model $R/models/$MODEL --host 127.0.0.1 --port 8767 \
  --api-key-file $R/run/api_key --n-gpu-layers 0 --device none --threads $THREADS --threads-batch $THREADS \
  --ctx-size 4096 --parallel 1 --batch-size 512 --ubatch-size 256 --jinja --reasoning off --reasoning-budget 0 \
  --cache-ram 256 --no-webui --metrics --no-slots --timeout 120
for i in $(seq 1 120); do curl -s -m 2 http://127.0.0.1:8767/health | grep -q ok && break; sleep 1; done
echo chat > "$OUT/PHASE"
end=$(( $(date +%s) + CHAT )); bad=0
while [ "$(date +%s)" -lt "$end" ]; do
  s=$(sample chat); echo "$s" >> "$OUT/samples.jsonl"
  if echo "$s" | python3 -c "import json,sys;s=json.load(sys.stdin);sys.exit(0 if (s['mem_avail_mb']<2500 or s['si']>50 or s['llm_gpu']!='none') else 1)"; then bad=$((bad+1)); else bad=0; fi
  if [ $bad -ge 10 ]; then echo "ABORT: unsafe headroom" | tee "$OUT/ABORTED"; break; fi
  systemctl --user is-active -q numenor-llm-test || { echo "trial server died" > "$OUT/DIED"; break; }
  [ -f "$OUT/STOP" ] && break
  sleep 1
done
journalctl --user -u numenor-llm-test --no-pager -n 400 | grep -vi "api_key\|authorization" > "$OUT/server.log"
systemctl --user stop numenor-llm-test
echo recovery > "$OUT/PHASE"; phase recovery "$REC"
echo done > "$OUT/PHASE"
