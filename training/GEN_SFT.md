# SINH DATASET SFT (3.000–5.000 mẫu) — `training/gen_sft.py`

> Mục tiêu: biến **corpus script/caption cũ của bạn** thành dataset SFT đúng template
> Ring 0 để train LoRA (mục 12 của `HANDOFF_CRAZYTOP_Tier1.txt`).
>
> **Chỉ thêm file mới** — không sửa file nào có sẵn trong pack:
> `training/gen_sft.py` (script) + `training/GEN_SFT.md` (file này).

## 1. Vì sao cần bước này
1. Đúng nội dung nhưng **sai giọng** (không giống văn bạn viết).
2. Đúng nội dung nhưng **sai format** (không ra đúng template HOOK/THÂN/CTA, caption, brief...).

## 2. Chạy nhanh
```bash
python3 training/gen_sft.py self-test
python3 training/gen_sft.py generate --corpus data/corpus --out training/sft.jsonl --target 4000 --backend extractive
python3 training/gen_sft.py check --data training/sft.jsonl
```

## 3. Chạy với Ollama local
```bash
python3 training/gen_sft.py generate --corpus data/corpus --out training/sft.jsonl --target 4000 --backend ollama --model qwen2.5:7b --workers 2
```
