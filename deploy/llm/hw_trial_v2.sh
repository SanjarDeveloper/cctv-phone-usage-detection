#!/usr/bin/env bash
# Bounded hardware-impact trial of a CANDIDATE chat model on egox. RUN ONLY AFTER APPROVAL.
#
#   NUMENOR_KEY=nmk_... MODEL=Qwen3.5-2B-Q8_0.gguf bash deploy/llm/hw_trial_v2.sh
#
# Phases: baseline (no candidate) -> chat (candidate loaded; the declared workload is driven from outside through
# a localhost tunnel to 127.0.0.1:8767 - e.g. scripts/eval_release.py, one request in flight) -> recovery.
# The candidate runs as a TRANSIENT unit (systemd-run; nothing is installed or enabled) with the production
# limits: MemoryHigh 2600M, MemoryMax 3000M, no swap, CPUQuota 300 %, 3 threads, 4K context, 1 slot, localhost + key.
#
# Samples every 2 s (samples.jsonl):
#   detection   app /health (needs a READ-ONLY machine key in NUMENOR_KEY): fps per camera, frame_age p50,
#               probe_ms p50, verifier result_age p50/p90      -> missing if no key (then fps is NOT measured)
#   verifier    vlm-service /health (localhost): calls, mean/p90 latency
#   candidate   llama /metrics: requests processing/deferred, prompt & decode tokens/s; RSS; cgroup memory.current,
#               memory.events (high/max/oom); GPU allocation by the candidate PID (must be none)
#   host        MemAvailable, vmstat si/so, CPU idle, GPU per-process memory
# Stops the candidate when (sustained 20 s): detection fps < 90 % of the baseline median, MemAvailable < 2500 MiB,
# swap-in > 50 pages/s; immediately on any candidate GPU allocation or a cgroup max/oom event.
set -uo pipefail
BASE=${BASE:-240}; CHAT=${CHAT:-480}; REC=${REC:-180}
L=/media/egox/42/NUMENOR_LLM
MODEL=${MODEL:-Qwen3.5-2B-Q8_0.gguf}
OUT=$L/trial_v2_$(date +%Y%m%d_%H%M); mkdir -p "$OUT"; ln -sfn "$OUT" $L/trial_latest
UNIT=numenor-llm-test; PORT=8767
KEY=$(cat $L/run/api_key)

det() {
  if [ -z "${NUMENOR_KEY:-}" ]; then echo 'null'; return; fi
  curl -s -m 2 -H "Authorization: Bearer $NUMENOR_KEY" http://127.0.0.1:8020/health | python3 -c '
import json,sys
try: h=json.load(sys.stdin)
except Exception: print("null"); sys.exit()
v=h.get("video",{}); r=h.get("verification",{})
print(json.dumps({"fps":{c["name"]:c.get("fps") for c in v.get("cameras",[])},
  "frame_age_p50":(v.get("frame_age_ms") or {}).get("p50"),"probe_p50":(h.get("detection",{}).get("probe_ms") or {}).get("p50"),
  "verify_age_p50":(r.get("result_age_ms") or {}).get("p50"),"verify_age_p90":(r.get("result_age_ms") or {}).get("p90")}))'
}
vlm() { curl -s -m 2 http://127.0.0.1:8765/health | python3 -c '
import json,sys
try: h=json.load(sys.stdin); print(json.dumps({k:h.get(k) for k in ("calls","mean_ms","p90_ms","errors")}))
except Exception: print("null")'; }
llm() { curl -s -m 2 -H "Authorization: Bearer $KEY" http://127.0.0.1:$PORT/metrics 2>/dev/null | python3 -c '
import json,sys
m={}
for l in sys.stdin:
    if l.startswith("llamacpp:"):
        k,v=l.split()[:2]; m[k.split(":")[1]]=float(v)
print(json.dumps({k:m.get(k) for k in ("requests_processing","requests_deferred","prompt_tokens_seconds","predicted_tokens_seconds","n_decode_total")} if m else None))'; }
cg() {
  local p; p=$(systemctl --user show $UNIT -p ControlGroup --value 2>/dev/null)
  local d=/sys/fs/cgroup$p
  if [ -n "$p" ] && [ -r $d/memory.current ]; then
    echo "{\"current_mb\":$(( $(cat $d/memory.current) / 1048576 )),\"events\":\"$(tr '\n' ' ' < $d/memory.events)\"}"
  else echo null; fi
}
sample() {
  local v m g P lg=none lr=0
  v=$(vmstat 1 2 | tail -1); m=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
  g=$(nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader,nounits | tr '\n' ';' | tr -d ' ')
  P=$(pgrep -f "port $PORT" | head -1)
  if [ -n "$P" ]; then
    echo "$g" | grep -qE "(^|;)$P," && lg=ALLOCATED
    lr=$(( $(awk '/VmRSS/ {print $2}' /proc/$P/status 2>/dev/null || echo 0) / 1024 ))
  fi
  echo "{\"t\":$(date +%s),\"phase\":\"$1\",\"cpu_idle\":$(echo $v|awk '{print $15}'),\"si\":$(echo $v|awk '{print $7}'),\"so\":$(echo $v|awk '{print $8}'),\"mem_avail_mb\":$m,\"gpu\":\"$g\",\"cand_gpu\":\"$lg\",\"cand_rss_mb\":$lr,\"det\":$(det),\"vlm\":$(vlm),\"llm\":$(llm),\"cgroup\":$(cg)}"
}
phase() { local end=$(( $(date +%s) + $2 )); while [ "$(date +%s)" -lt "$end" ]; do sample "$1" >> "$OUT/samples.jsonl"; sleep 1; done; }
fps_total() { python3 -c "import json,sys; d=json.loads(sys.argv[1]).get('det') or {}; print(sum(v or 0 for v in (d.get('fps') or {}).values()))" "$1"; }

echo "{\"model\":\"$MODEL\",\"base\":$BASE,\"chat\":$CHAT,\"recovery\":$REC,\"detection_key\":$([ -n "${NUMENOR_KEY:-}" ] && echo true || echo false)}" > "$OUT/trial.json"
echo baseline > "$OUT/PHASE"; phase baseline "$BASE"
BASE_FPS=$(python3 -c "
import json,statistics as S
f=[sum(v or 0 for v in ((json.loads(l).get('det') or {}).get('fps') or {}).values()) for l in open('$OUT/samples.jsonl')]
f=[x for x in f if x>0]; print(S.median(f) if f else 0)")
echo "baseline_fps $BASE_FPS" >> "$OUT/trial.json"
T0=$(date +%s.%N)
systemd-run --user --unit=$UNIT --collect -p MemoryHigh=2600M -p MemoryMax=3000M -p MemorySwapMax=0 \
  -p CPUQuota=300% -p CPUWeight=20 -p Nice=10 -p IOWeight=20 --setenv=CUDA_VISIBLE_DEVICES= --setenv=GGML_CUDA_DISABLE=1 \
  $L/llama-server --model $L/models/$MODEL --host 127.0.0.1 --port $PORT --api-key-file $L/run/api_key \
  --n-gpu-layers 0 --device none --threads 3 --threads-batch 3 --ctx-size 4096 --parallel 1 --batch-size 512 \
  --ubatch-size 256 --jinja --reasoning off --reasoning-budget 0 --cache-ram 256 --no-webui --metrics --no-slots --timeout 60
for i in $(seq 1 120); do curl -s -m 1 http://127.0.0.1:$PORT/health | grep -q '"ok"' && break; sleep 0.5; done
echo "cold_load_s $(python3 -c "import time;print(round(time.time()-$T0,1))")" >> "$OUT/trial.json"
echo chat > "$OUT/PHASE"
end=$(( $(date +%s) + CHAT )); bad=0
while [ "$(date +%s)" -lt "$end" ]; do
  s=$(sample chat); echo "$s" >> "$OUT/samples.jsonl"
  hard=$(echo "$s" | python3 -c "
import json,sys; s=json.load(sys.stdin); ev=(s.get('cgroup') or {}).get('events','')
d=dict(zip(ev.split()[::2],map(int,ev.split()[1::2]))) if ev else {}
print('hard' if s['cand_gpu']!='none' or d.get('max',0)>0 or d.get('oom',0)>0 else 'ok')")
  if [ "$hard" = hard ]; then echo "ABORT: candidate GPU allocation or cgroup max/oom event" | tee "$OUT/ABORTED"; break; fi
  soft=$(echo "$s" | python3 -c "
import json,sys; s=json.load(sys.stdin); base=float('$BASE_FPS' or 0)
fps=sum(v or 0 for v in ((s.get('det') or {}).get('fps') or {}).values())
print('bad' if s['mem_avail_mb']<2500 or s['si']>50 or (base>0 and s.get('det') and fps<0.9*base) else 'ok')")
  if [ "$soft" = bad ]; then bad=$((bad+1)); else bad=0; fi
  if [ $bad -ge 10 ]; then echo "ABORT: sustained detection degradation / memory pressure for 20 s" | tee "$OUT/ABORTED"; break; fi
  [ -f "$OUT/STOP" ] && break
  sleep 1
done
journalctl --user -u $UNIT --no-pager -n 600 | grep -vi "api.key\|authorization" > "$OUT/server.log"
systemctl --user show $UNIT -p MemoryPeak -p MemoryMax > "$OUT/cgroup_final.txt" 2>/dev/null
systemctl --user stop $UNIT
echo recovery > "$OUT/PHASE"; phase recovery "$REC"
echo done > "$OUT/PHASE"
