# Swarm serving presets

Optional multi-GPU llama.cpp layout for the flag-gated swarm mode
(`payload.json` / profile: `orchestrator.swarm.enabled: true`, default false).
The runtime never installs serving dependencies; these are operator presets.

## Two servers, one per GPU

| Server | GPU | Role class | Port | Flags |
|--------|-----|-----------|------|-------|
| main | GPU 0 | planner / codegen | 8080 | `-np 2 -fa --cache-type-k q8_0 --cache-type-v q8_0 -c 16384` |
| small | GPU 1 | verifier / mutator (<= 4B) | 8081 | `-np 4 -c 8192` |

```bash
# main model (planner + codegen, 2 parallel slots, KV cache q8_0)
CUDA_VISIBLE_DEVICES=0 llama-server -m models/<main>.gguf \
  --host 127.0.0.1 --port 8080 --alias local-model \
  -np 2 -fa --cache-type-k q8_0 --cache-type-v q8_0 -c 16384 \
  -ngl 99 -t 8

# small model (verifier + mutator, up to 4B params, 4 parallel slots)
CUDA_VISIBLE_DEVICES=1 llama-server -m models/<small-4b>.gguf \
  --host 127.0.0.1 --port 8081 --alias local-small \
  -np 4 -c 8192 -ngl 99 -t 8
```

- Set `CUDA_VISIBLE_DEVICES` per process (one GPU per server), never both
  servers on the same device.
- Do **not** use `--tensor-split` for throughput: cross-GPU tensor splitting
  costs more in PCIe/NVLink traffic than it gains for these model sizes.
- MoE models: offload expert tensors to CPU with `--n-cpu-moe` (and keep the
  attention/KV cache on the GPU) instead of tensor-splitting across cards.
- Slot counts (`-np`) are probed by `LlmPool.slot` from `/props` or `/slots`;
  `modules/loop/swarm_backpressure.py` reads the same server slots and
  in-process scheduler queue, downgrading workers to deterministic `scout`
  roles or pausing admission when the queue grows.
- Role floors live in `config/orchestrator.yaml` `swarm.roles` (scout no LLM,
  codegen/planner 7B, verifier/mutator 3B; overridable per payload).

Example payload toggle:

```json
{"orchestrator": {"swarm": {"enabled": true}}}
```
