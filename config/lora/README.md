# Local LoRA presets

Optional QLoRA presets consumed by `scripts/train_local_lora.py` (SFT, DPO or
KTO). Training dependencies live in `requirements-lora.txt` and are never
installed by the runtime or exercised in CI. Default runtime behaviour does not
depend on fine-tuning; use `--dry-run` to validate a dataset without GPUs.

## Merge, GGUF conversion and llama-server reload

Training writes the adapter to `training.output_dir`. The script then closes the
serving pipeline automatically (and `--dry-run` prints the same plan without
executing it):

1. `trainer.save_model(adapter_dir)` saves the LoRA adapter.
2. `trainer.model.merge_and_unload()` merges it into the base weights under
   `<out>/merged`.
3. `convert_hf_to_gguf.py` (from llama.cpp; override with `LLAMA_CPP_CONVERT`,
   or place it in `external/llama.cpp/`) converts `<out>/merged` into
   `<out>/<name>.gguf` (`--outtype f16|bf16|q8_0`, `--gguf-out` override).
4. Reload the local runtime with the manifest `reload` command, for example:
   `llama-server -m <out>/<name>.gguf --host 127.0.0.1 --port 8080 -np 2 -c 16384 -fa --cache-type-k q8_0 --cache-type-v q8_0`
   (or point `scripts/lazy_llamacpp_serve.sh` / `llm_model_llamacpp` at the GGUF).

Presets target the served Qwen3.8 family (matching `scripts/lazy_llamacpp_setup.sh`).
`requirements-lora.txt` is optional training-only and is never installed by the
runtime or CI; dry-run validation needs no GPU and no training packages.
