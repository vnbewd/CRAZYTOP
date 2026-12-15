"""LoRA/QLoRA cho CRAZYTOP trên base Qwen2.5-3B (hoặc 7B).

Cài: pip install unsloth trl datasets
Chạy: python training/lora_unsloth.py --data training/sft.jsonl --out out/crazytop-lora

Khuyến nghị:
- 3.000–5.000 mẫu chất lượng > 50.000 mẫu rác.
- 60% tiếng Việt / 40% tiếng Anh để giữ khả năng dịch hai chiều.
- Mọi mẫu dùng ĐÚNG system prompt trong app/system_prompt.txt (cùng template = không lệch lúc inference).
"""
from __future__ import annotations

import argparse
from pathlib import Path

from datasets import load_dataset
from trl import SFTConfig, SFTTrainer
from unsloth import FastLanguageModel


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="unsloth/Qwen2.5-3B-Instruct-bnb-4bit")
    ap.add_argument("--data", default="training/sft.jsonl")
    ap.add_argument("--out", default="out/crazytop-lora")
    ap.add_argument("--epochs", type=float, default=3.0)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bs", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--max-len", type=int, default=4096)
    args = ap.parse_args()

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.base,
        max_seq_length=args.max_len,
        dtype=None,
        load_in_4bit=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=16,
        lora_alpha=32,
        lora_dropout=0.05,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    ds = load_dataset("json", data_files=args.data, split="train")

    def to_text(rec: dict) -> dict:
        return {"text": tokenizer.apply_chat_template(rec["messages"], tokenize=False)}

    ds = ds.map(to_text, remove_columns=ds.column_names)

    trainer = SFTTrainer(
        model=model,
        tokenizer=tokenizer,
        train_dataset=ds,
        args=SFTConfig(
            output_dir=args.out,
            num_train_epochs=args.epochs,
            per_device_train_batch_size=args.bs,
            gradient_accumulation_steps=args.grad_accum,
            learning_rate=args.lr,
            lr_scheduler_type="cosine",
            warmup_ratio=0.03,
            logging_steps=10,
            save_strategy="epoch",
            bf16=True,
            max_seq_length=args.max_len,
            dataset_text_field="text",
            packing=True,
        ),
    )
    trainer.train()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(out / "lora"))
    tokenizer.save_pretrained(str(out / "lora"))

    # Xuất GGUF để nạp vào Ollama trên VPS
    model.save_pretrained_gguf(str(out / "gguf"), tokenizer, quantization_method="q4_k_m")
    print(f"Xong. GGUF ở: {out / 'gguf'}")


if __name__ == "__main__":
    main()
