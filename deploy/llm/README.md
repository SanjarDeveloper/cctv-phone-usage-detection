# Numenor local chat model (CPU-only llama.cpp + Qwen3-1.7B)

Separate from Moondream2 and from the detection pipeline: its own process, no GPU, localhost only.
Nothing here is installed or started on egox without approval.

## Pinned artifacts (verified 2026-09-24)
| Item | Pin | Licence | Integrity |
|---|---|---|---|
| llama.cpp | release `b11160`, commit `70c4e1582e37e4fd94104eb09301711a0f2675bc`, asset `llama-b11160-bin-ubuntu-x64.tar.gz` (CPU build, 17 MB) | MIT | sha256 `48ece242…d49e435` (GitHub release digest), `ldd` shows no CUDA/Vulkan/HIP/SYCL |
| Model | `Qwen/Qwen3-1.7B-GGUF` @ revision `90862c4b9d2787eaed51d12237eafdfe7c5f6077`, file `Qwen3-1.7B-Q8_0.gguf` (1 834 426 016 B) | Apache-2.0 (base `Qwen/Qwen3-1.7B`) | sha256 `061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a` (HF LFS) |

`install_llm.sh` downloads exactly these, checks size + sha256, refuses a binary that links a GPU runtime,
creates a random API key file (0600), writes `PROVENANCE.txt`, installs the user unit - and does NOT start it.

## Service (`numenor-llm.service`) - every tunable
| Parameter | Value | Why |
|---|---|---|
| `--host` / `--port` | `127.0.0.1` / `8766` | never reachable from the LAN or the tunnel |
| `--api-key-file` | `/media/egox/42/NUMENOR_LLM/run/api_key` | even local processes need the key; the key never reaches the browser or logs |
| `--n-gpu-layers 0 --device none`, `CUDA_VISIBLE_DEVICES=` | no GPU | the GPU belongs to DeepStream + Moondream2 (6.3 of 8 GiB used) |
| `--threads 3 --threads-batch 3`, `CPUQuota=300%`, `CPUWeight=20`, `Nice=10` | 3 of 12 threads, lowest priority | leaves cores for DeepStream's CPU side and the Python probe |
| `--ctx-size 4096`, `--parallel 1` | one active generation, ~4K context | memory bound; the app queues at most `max_waiting` more |
| `--cache-ram 256` | 256 MiB prompt cache | llama.cpp's default is 8 GiB - unsafe next to detection |
| `--batch-size 512 --ubatch-size 256` | defaults-ish | prompt processing chunking |
| `--jinja --chat-template-kwargs {"enable_thinking": false} --reasoning-budget 0` | non-thinking mode | verified present in the pinned binary's `--help`; the app also sends `chat_template_kwargs` per request |
| `--no-webui --no-slots --metrics` | no UI, no slot dump, Prometheus metrics on localhost | |
| `--timeout 60` | server read/write timeout | app-side timeouts are shorter |
| `MemoryHigh=2600M MemoryMax=3000M MemorySwapMax=0` | hard RAM ceiling, no swap | model ~1.9 GB mmap + KV cache for 4K ctx + buffers |
| `Restart=on-failure` | | |

App side (`config.yaml` → `assistant.provider`, all optional): `timeout_s` 20, `max_tokens` 320 (interpretation),
`narrate_max_tokens` 160, `max_concurrency` 1, `max_waiting` 4 (beyond: "busy"), `assistant.narrate` true,
`assistant.turn_deadline_s` 60, `assistant.report_capacity` 4, `assistant.report_timeout_s` 30.

## Enabling (after approval of the hardware trial result)
```yaml
assistant:
  provider:
    name: local_llama
    enabled: true
    base_url: "http://127.0.0.1:8766/v1"          # non-localhost URLs are refused by the code
    model: "qwen3-1.7b-q8_0"
    api_key_file: "/media/egox/42/NUMENOR_LLM/run/api_key"
```
The container uses `--network host`, so it reaches 127.0.0.1:8766; the key file must be readable inside the
container (mount path identical under /media/egox/42).

## Controlled hardware trial (`hw_trial.sh`, needs approval + a read-only machine key)
baseline (no chat) -> bounded synthetic chat (`scripts/llm_load.py`, questions from the held-out set only)
-> recovery. Records CPU, MemAvailable, swap-in/out, GPU memory per process (asserts none for llama-server),
detection fps / frame age / verifier p50-p90, and chat time-to-interpretation, total time, tokens/s.
Aborts automatically on MemAvailable < 2.5 GiB, persistent swap-in, >10 % fps drop, or any GPU allocation
by the chat process. Do not infer chat speed from Moondream latency.

## Rollback
`systemctl --user stop numenor-llm && systemctl --user disable numenor-llm`, set `assistant.provider.name: rules`
(or `enabled: false`) and restart the console. Nothing else depends on the model; files live only under
`/media/egox/42/NUMENOR_LLM`.

## Qwen3.5-2B candidate (release prepared 2026-09-25, NOT activated)
| | |
|---|---|
| file | `unsloth/Qwen3.5-2B-GGUF` @ `f6d5376be1edb4d416d56da11e5397a961aca8ae`, `Qwen3.5-2B-Q8_0.gguf`, 2,012,012,800 B, sha256 `1b04acba…21f2c1` (verified on egox and laptop) |
| base / licence | `Qwen/Qwen3.5-2B` @ `15852e8c…`, Apache-2.0; the GGUF is a **community** quantisation (Qwen ships no official GGUF) |
| runtime | llama.cpp b11160 `70c4e158` CPU build (unchanged) |
| chat template | GGUF-embedded, sha256 `7f0e5290…d2ed67`; thinking only if `enable_thinking` is true |
| non-thinking | `--reasoning off --reasoning-budget 0` (the per-template kwarg flag is deprecated in b11160); probe: no reasoning_content, no `<think>` |
| text only | no `--mmproj`; `/props` modalities vision=false; `install_qwen35.sh` refuses a projector in models/ |
| limits | unchanged: 3 threads, 4K context, 1 slot, 127.0.0.1 + key, MemoryHigh 2600M / Max 3000M, no swap, CPUQuota 300 % |
| grammar | the TurnPlan schema converts completely (HH:MM pattern without `\d` / inner anchors); server re-validates |
| overflow | a prompt above 4K -> HTTP 400 `exceed_context_size_error` -> Basic matching answers (note shown) |

The unit now takes the model from `model.env` (`MODEL_FILE=`): `model.env.qwen35-2b` or `model.env.qwen3-1.7b`.

### Deploy (each step needs approval)
```
bash deploy/release/build_release.sh <commit>          # laptop: release.tar + MANIFEST + CHECKSUMS
scp -r release_out/numenor_<commit> egox:/media/egox/42/DS_TEST/
bash deploy/llm/install_qwen35.sh                        # egox: verify the model file (no service change)
bash /media/egox/42/DS_TEST/numenor_<commit>/…/apply_release.sh <release_dir>        # dry run
bash …/apply_release.sh <release_dir> --go               # backup, stale files -> backup, extract, config patch
systemctl --user daemon-reload && systemctl --user restart numenor-llm   # LLM -> Qwen3.5-2B
docker restart phonewatch-ds                             # new application code (detection restarts ~30 s)
```
### Rollback
* Model only (keeps the fixes): `cp deploy/model.env.qwen3-1.7b deploy/model.env && systemctl --user restart numenor-llm`
  and in config.yaml `model: "qwen3-1.7b-q8_0"` (label only).
* Assistant to Basic matching: `assistant.provider.name: rules` + `docker restart phonewatch-ds`.
* Whole release: `bash deploy/release/rollback.sh <backup_dir> [--go]` then restart both.
