# Local LoRA presets

Optional QLoRA presets consumed by `scripts/train_local_lora.py` (SFT, DPO or
KTO). Training dependencies live in `requirements-lora.txt` and are never
installed by the runtime or exercised in CI. Default runtime behaviour does not
depend on fine-tuning; use `--dry-run` to validate a dataset without GPUs.
