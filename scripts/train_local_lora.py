#!/usr/bin/env python3
"""Train a local LoRA/QLoRA adapter for LazyOwn (SFT, DPO or KTO).

This script is intentionally manual/offline. It reads the loop's exported
datasets (``sessions/model/sft``, ``sessions/model/preferences`` or raw JSONL),
validates them without heavy dependencies under ``--dry-run``, and only then
imports ``transformers``, ``peft``, ``datasets`` and ``trl``. Missing optional
packages fail with a clear installation hint.

Examples::

    python scripts/train_local_lora.py --dry-run --preset config/lora/7b_qlora.yaml \
        --data sessions/model/sft/train.jsonl
    python scripts/train_local_lora.py --mode dpo --data sessions/model/preferences/dpo_train.jsonl \
        --out sessions/model/lora/dpo_7b
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODES = ("sft", "dpo", "kto")


def _yaml_load(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        return {}
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def validate_rows(mode: str, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Return rows valid for the selected training mode and skipped count."""
    valid: list[dict[str, Any]] = []
    skipped = 0
    for row in rows:
        if mode == "sft":
            messages = row.get("messages")
            if isinstance(messages, list) and any(m.get("role") == "assistant" for m in messages if isinstance(m, dict)):
                valid.append(row)
            elif str(row.get("prompt") or "").strip() and str(row.get("completion") or row.get("chosen") or "").strip():
                valid.append({"messages": [{"role": "user", "content": str(row["prompt"])}, {"role": "assistant", "content": str(row.get("completion") or row.get("chosen"))}]})
            else:
                skipped += 1
        elif mode == "dpo":
            if all(str(row.get(key) or "").strip() for key in ("prompt", "chosen", "rejected")):
                valid.append(row)
            else:
                skipped += 1
        else:
            if str(row.get("prompt") or "").strip() and str(row.get("completion") or "").strip() and "label" in row:
                valid.append(row)
            else:
                skipped += 1
    return valid, skipped


def build_dataset(mode: str, rows: list[dict[str, Any]]):
    """Build a HuggingFace Dataset from validated rows."""
    from datasets import Dataset

    if mode == "sft":
        return Dataset.from_list([{"messages": row["messages"]} for row in rows])
    if mode == "dpo":
        return Dataset.from_list([{"prompt": row["prompt"], "chosen": row["chosen"], "rejected": row["rejected"]} for row in rows])
    return Dataset.from_list([{"prompt": row["prompt"], "completion": row["completion"], "label": bool(row["label"])} for row in rows])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manual LoRA/QLoRA trainer for LazyOwn exports")
    parser.add_argument("--preset", default="", help="YAML preset (config/lora/*.yaml)")
    parser.add_argument("--base-model", default="", help="HF model id or local path")
    parser.add_argument("--mode", choices=MODES, default="")
    parser.add_argument("--data", required=True, help="Training JSONL path")
    parser.add_argument("--out", default="", help="Adapter output directory")
    parser.add_argument("--epochs", type=int, default=0)
    parser.add_argument("--lr", type=float, default=0.0)
    parser.add_argument("--lora-r", type=int, default=0)
    parser.add_argument("--lora-alpha", type=int, default=0)
    parser.add_argument("--max-seq-length", type=int, default=0)
    parser.add_argument("--qlora", action="store_true", help="Enable 4-bit QLoRA (requires bitsandbytes)")
    parser.add_argument("--dry-run", action="store_true", help="Validate data/plan without importing training libraries")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    preset = _yaml_load(Path(args.preset)) if args.preset else {}
    training = dict(preset.get("training") or {})
    lora = dict(preset.get("lora") or {})
    quantization = dict(preset.get("quantization") or {})
    mode = args.mode or str(preset.get("mode") or "sft")
    base = args.base_model or str(preset.get("base_model") or "")
    out = args.out or str(training.get("output_dir") or "sessions/model/lora/adapter")
    data_path = Path(args.data)
    rows = _load_jsonl(data_path)
    valid, skipped = validate_rows(mode, rows)
    plan = {
        "mode": mode,
        "base_model": base or "(required)",
        "data": str(data_path),
        "rows": len(rows),
        "valid_rows": len(valid),
        "skipped_rows": skipped,
        "output_dir": out,
        "qlora": bool(args.qlora or quantization.get("load_in_4bit")),
        "lora_r": int(args.lora_r or lora.get("r", 16)),
        "lora_alpha": int(args.lora_alpha or lora.get("alpha", 32)),
        "epochs": int(args.epochs or training.get("epochs", 2)),
        "learning_rate": float(args.lr or training.get("learning_rate", 2e-4)),
        "max_seq_length": int(args.max_seq_length or training.get("max_seq_length", 2048)),
    }
    if args.dry_run:
        print(json.dumps({"dry_run": True, "plan": plan}, indent=2, sort_keys=True))
        return 0 if valid else 1
    if not valid:
        print("error: no valid rows for mode after validation", file=sys.stderr)
        return 1
    if not base:
        print("error: --base-model or preset base_model is required", file=sys.stderr)
        return 2
    try:
        import torch
        from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
        from transformers import AutoModelForCausalLM, AutoTokenizer, TrainingArguments
    except ImportError as exc:
        print(
            f"error: missing optional training dependency ({exc.name}). "
            "Install with: pip install -r requirements-lora.txt",
            file=sys.stderr,
        )
        return 3
    try:
        from trl import DPOConfig, DPOTrainer, KTOConfig, KTOTrainer, SFTConfig, SFTTrainer
    except ImportError as exc:
        print(f"error: missing optional trl dependency ({exc.name}). Install: pip install -r requirements-lora.txt", file=sys.stderr)
        return 3
    quant_kwargs: dict[str, Any] = {}
    if plan["qlora"]:
        quant_kwargs = {
            "load_in_4bit": True,
            "bnb_4bit_quant_type": str(quantization.get("bnb_4bit_quant_type", "nf4")),
            "bnb_4bit_compute_dtype": torch.bfloat16,
        }
    tokenizer = AutoTokenizer.from_pretrained(base, trust_remote_code=True)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    model = AutoModelForCausalLM.from_pretrained(base, trust_remote_code=True, device_map="auto", **quant_kwargs)
    if plan["qlora"]:
        model = prepare_model_for_kbit_training(model)
    lora_config = LoraConfig(
        r=plan["lora_r"],
        lora_alpha=plan["lora_alpha"],
        lora_dropout=float(lora.get("dropout", 0.05)),
        target_modules=list(lora.get("target_modules") or ["q_proj", "k_proj", "v_proj", "o_proj"]),
        task_type="CAUSAL_LM",
    )
    model = get_peft_model(model, lora_config)
    dataset = build_dataset(mode, valid)
    common = {
        "output_dir": out,
        "num_train_epochs": plan["epochs"],
        "learning_rate": plan["learning_rate"],
        "per_device_train_batch_size": int(training.get("batch_size", 1)),
        "gradient_accumulation_steps": int(training.get("gradient_accumulation_steps", 8)),
        "logging_steps": 10,
        "save_strategy": "epoch",
        "bf16": torch.cuda.is_available(),
        "report_to": [],
    }
    if mode == "sft":
        config = SFTConfig(**common, max_length=plan["max_seq_length"])
        trainer = SFTTrainer(model=model, args=config, train_dataset=dataset, processing_class=tokenizer)
    elif mode == "dpo":
        config = DPOConfig(**common, max_length=plan["max_seq_length"], max_prompt_length=max(128, plan["max_seq_length"] // 2))
        trainer = DPOTrainer(model=model, args=config, train_dataset=dataset, processing_class=tokenizer)
    else:
        config = KTOConfig(**common, max_length=plan["max_seq_length"])
        trainer = KTOTrainer(model=model, args=config, train_dataset=dataset, processing_class=tokenizer)
    trainer.train()
    trainer.save_model(out)
    tokenizer.save_pretrained(out)
    manifest = {"schema": "lazyown.local-lora/v1", "plan": plan, "saved": out}
    Path(out).mkdir(parents=True, exist_ok=True)
    (Path(out) / "lazyown_lora_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
