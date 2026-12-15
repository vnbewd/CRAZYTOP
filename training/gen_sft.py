#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_sft.py — Sinh 3.000–5.000 mẫu SFT cho CRAZYTOP từ corpus script/caption cũ.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import random
import re
import sys
import tempfile
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence
from urllib import error as urlerror
from urllib import request as urlrequest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = 1
DEFAULT_TARGET = 4000
HARD_MIN, HARD_MAX = 3000, 5000

LANGS = ("vi", "en", "zh")
LANG_NAME = {
    "vi": "Vietnamese (tiếng Việt)",
    "en": "English",
    "zh": "Simplified Chinese (简体中文)",
}

SUPPORTED_EXT = {".txt", ".md", ".markdown", ".jsonl", ".json", ".csv", ".srt", ".vtt", ".log"}
AUTO_CORPUS_DIRS = ("corpus", "data/corpus", "scripts", "captions", "training/corpus")

TASKS: dict[str, dict[str, Any]] = {
    "video_script":   {"weight": 0.26, "extractive": True,  "skill": "video_script"},
    "caption_social": {"weight": 0.22, "extractive": True,  "skill": "caption_social"},
    "research_brief": {"weight": 0.16, "extractive": True,  "skill": "research_brief"},
    "football_stats": {"weight": 0.10, "extractive": True,  "skill": "football_stats"},
    "title_hook":     {"weight": 0.07, "extractive": True,  "skill": "video_script"},
    "qa_summary":     {"weight": 0.08, "extractive": True,  "skill": "research_brief"},
    "pipeline_code":  {"weight": 0.04, "extractive": False, "skill": "pipeline_code"},
    "translate_en":   {"weight": 0.07, "extractive": False, "skill": None},
}

VI_STOP = set(
    "và của là có không được cho với thì mà này kia những các một hai ba rồi đã đang sẽ "
    "trong ngoài trên dưới ra vào lên xuống nhưng vì nên nếu khi sau trước đây đó này "
    "rất quá lắm cũng vẫn còn phải bị để về tới từ theo tại do khi mà nó họ mình bạn "
    "chúng ta tôi anh em ông bà người cái con chiếc việc điều chuyện thứ lần".split()
)
EN_STOP = set(
    "the a an and or but of to in on at for with from by as is are was were be been "
    "being it its this that these those he she they we you i not no do does did have "
    "has had will would can could should may might than then there here about into "
    "over under more most very just also only some any all one two three".split()
)

BANNED_OPENINGS = (
    "chắc chắn rồi", "câu hỏi hay", "tất nhiên rồi", "dưới đây là", "đây là kết quả",
    "certainly", "of course", "great question", "here is the", "here's the",
)

PLACEHOLDER_PAT = re.compile(
    r"(<DÁN NGUYÊN VĂN|TODO|FIXME|lorem ipsum|\[CẦN ĐIỀN\]|\.\.\.\s*$|…\s*$)",
    re.IGNORECASE,
)

RE_DIGIT = re.compile(r"\d")
RE_WORD = re.compile(r"[0-9A-Za-zÀ-ỹĐđ]+", re.UNICODE)
RE_VI_CHAR = re.compile(r"[àáảãạăâằắẳẵặầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.IGNORECASE)
RE_MD_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)]*)\)")
RE_WS = re.compile(r"[ \t\u00a0]+")
RE_MULTI_NL = re.compile(r"\n{3,}")


def norm_ws(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = RE_WS.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return RE_MULTI_NL.sub("\n\n", text).strip()


def norm_key(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def tokenize(text: str) -> list[str]:
    return [w for w in RE_WORD.findall(unicodedata.normalize("NFC", text).lower()) if w]


def unaccent(text: str) -> str:
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn")


def vi_ratio(text: str) -> float:
    letters = sum(1 for ch in text if ch.isalpha())
    return (len(RE_VI_CHAR.findall(text)) / letters) if letters else 0.0


def detect_lang(text: str) -> str:
    if vi_ratio(text) > 0.015:
        return "vi"
    toks = tokenize(text)
    if not toks:
        return "vi"
    en_hits = sum(1 for t in toks if t in EN_STOP)
    vi_hits = sum(1 for t in toks if t in VI_STOP)
    if en_hits > vi_hits * 1.2:
        return "en"
    return "vi" if vi_hits else ("en" if en_hits else "vi")


ABBREV = ("tp.", "v.d.", "vd.", "p.", "tr.", "vv.", "v.v.", "q.", "ths.", "ts.", "tx.", "hcm.")


def split_sentences(text: str, min_len: int = 18) -> list[str]:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for para in re.split(r"\n+", text):
        para = para.strip(" \t-–—•*#>")
        if not para:
            continue
        parts = re.split(r"(?<=[.!?…])\s+", para)
        buf = ""
        for part in parts:
            part = part.strip()
            if not part:
                continue
            if buf:
                if buf.lower().endswith(ABBREV) or len(buf) < 12:
                    buf = f"{buf} {part}"
                    continue
                out.append(buf)
                buf = part
            else:
                buf = part
        if buf:
            out.append(buf)

    final: list[str] = []
    for sent in out:
        if len(sent) <= 420:
            final.append(sent)
            continue
        for piece in re.split(r"(?<=[,;:])\s+", sent):
            piece = piece.strip()
            if piece:
                final.append(piece)
    return [s for s in final if len(s) >= min_len]


def keywords(text: str, k: int = 8) -> list[str]:
    toks = [t for t in tokenize(text) if len(t) > 2 and t not in VI_STOP and t not in EN_STOP]
    return [w for w, _ in Counter(toks).most_common(k)]


GENERIC_WORDS = set(
    "tạo ra tình huống đáng chú ý thứ trong phút hiệp trận bàn bóng cầu thủ đội "
    "number moment created notable second early minute match goal ball team player".split()
)


def hashtags(text: str, k: int = 6) -> str:
    tags: list[str] = []
    candidates = [w for w in keywords(text, k * 6) if w not in GENERIC_WORDS and len(w) >= 3]
    candidates.sort(key=lambda w: (-len(w), w))
    for word in candidates:
        slug = re.sub(r"[^a-z0-9]", "", unaccent(word))
        if 2 <= len(slug) <= 24 and slug not in tags:
            tags.append(slug)
        if len(tags) >= k:
            break
    return " ".join(f"#{t}" for t in tags)


def simhash(text: str) -> int:
    toks = tokenize(text)
    if not toks:
        return 0
    vec = [0] * 64
    for tok in toks:
        h = int(hashlib.blake2b(tok.encode("utf-8", "replace"), digest_size=8).hexdigest(), 16)
        for i in range(64):
            vec[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i in range(64):
        if vec[i] > 0:
            out |= 1 << i
    return out


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


class Deduper:
    def __init__(self, max_distance: int = 3) -> None:
        self.max_distance = max_distance
        self.exact: set[str] = set()
        self.bands: list[dict[int, list[int]]] = [defaultdict(list) for _ in range(4)]

    def seen(self, user: str, assistant: str) -> bool:
        key = sha1(norm_key(user) + "\x1f" + norm_key(assistant))
        if key in self.exact:
            return True
        sig = simhash(assistant)
        for idx, band in enumerate(self.bands):
            for other in band.get((sig >> (16 * idx)) & 0xFFFF, ()):
                if hamming(sig, other) <= self.max_distance:
                    return True
        return False

    def add(self, user: str, assistant: str) -> None:
        key = sha1(norm_key(user) + "\x1f" + norm_key(assistant))
        self.exact.add(key)
        sig = simhash(assistant)
        for idx in range(4):
            self.bands[idx][(sig >> (16 * idx)) & 0xFFFF].append(sig)


def build_system(lang: str, task: str, mode: str = "core") -> str:
    lang = lang if lang in LANGS else "vi"
    try:
        from core.prompt import build_system_prompt  # type: ignore
        return build_system_prompt(lang)
    except Exception:
        raw_path = ROOT / "core" / "system_prompt.txt"
        if raw_path.exists():
            raw = raw_path.read_text(encoding="utf-8")
            m = re.search(r"^\[BEGIN PROMPT\]\s*$", raw, re.M)
            n = re.search(r"^\[END PROMPT\]\s*$", raw, re.M)
            core = raw[m.end():n.start()].strip() if (m and n and n.start() > m.start()) else raw.strip()
        else:
            core = "Bạn là trợ lý CRAZYTOP."
        return (
            core.replace("{LANG_NAME}", LANG_NAME[lang])
            + "\n\n## KHOÁ NGÔN NGỮ LƯỢT NÀY\n"
            + f"IMPORTANT: Reply ONLY in {LANG_NAME[lang]}."
        )


def system_hashes(mode: str) -> dict[str, str]:
    return {f"core:{lang}": sha1(build_system(lang, "", "core")) for lang in ("vi", "en", "zh")}


@dataclass
class Doc:
    rel: str
    lang: str
    text: str
    chars: int = 0

    def __post_init__(self) -> None:
        self.chars = len(self.text)


@dataclass
class Chunk:
    rel: str
    lang: str
    idx: int
    text: str

    @property
    def cid(self) -> str:
        return f"{self.rel}#{self.idx}"


def read_text_any(path: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "cp1258", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return path.read_bytes().decode("utf-8", "replace")


def clean_markdown(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = RE_MD_LINK.sub(r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)
    return text


def parse_srt(text: str) -> str:
    lines: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.upper() == "WEBVTT" or re.match(r"^\d+$", s):
            continue
        if re.match(r"^\d{1,2}:\d{2}(:\d{2})?[,.]\d{1,3}\s*-->", s):
            continue
        lines.append(re.sub(r"<[^>]+>", "", s))
    return " ".join(lines)


def parse_jsonl_text(text: str) -> str:
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                for k in ("content", "text", "script", "caption", "body", "output", "answer"):
                    if isinstance(obj.get(k), str):
                        out.append(obj[k])
                        break
            elif isinstance(obj, str):
                out.append(obj)
        except json.JSONDecodeError:
            out.append(line)
    return "\n".join(out)


def load_documents(paths: Sequence[Path], min_doc_chars: int = 250) -> tuple[list[Doc], list[str]]:
    warnings: list[str] = []
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            for p in sorted(path.rglob("*")):
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXT and not p.name.startswith("."):
                    files.append(p)
        elif path.is_file():
            files.append(path)

    docs: list[Doc] = []
    for path in files:
        raw = read_text_any(path)
        ext = path.suffix.lower()
        if ext in (".srt", ".vtt"):
            text = parse_srt(raw)
        elif ext in (".jsonl", ".json"):
            text = parse_jsonl_text(raw)
        elif ext == ".csv":
            rows = list(csv.reader(io.StringIO(raw)))
            text = "\n".join(" ".join(cell for cell in row if cell.strip()) for row in rows)
        elif ext in (".md", ".markdown"):
            text = clean_markdown(raw)
        else:
            text = raw
        text = norm_ws(text)
        if len(text) >= min_doc_chars:
            docs.append(Doc(rel=path.name, lang=detect_lang(text), text=text))
    return docs, warnings


def build_chunks(docs: Sequence[Doc], min_chars: int, max_chars: int) -> list[Chunk]:
    chunks: list[Chunk] = []
    for doc in docs:
        buf: list[str] = []
        size = 0
        idx = 0
        for sent in split_sentences(doc.text):
            if size + len(sent) + 1 > max_chars and size >= min_chars:
                chunks.append(Chunk(doc.rel, doc.lang, idx, " ".join(buf).strip()))
                idx += 1
                buf, size = [], 0
            buf.append(sent)
            size += len(sent) + 1
        if buf and (size >= min_chars or not chunks):
            chunks.append(Chunk(doc.rel, doc.lang, idx, " ".join(buf).strip()))
    return chunks


def clip_sentence(text: str, max_words: int = 28) -> str:
    words = text.split()
    return " ".join(words[:max_words]).rstrip(".,;:") if len(words) > max_words else text.strip()


def reject_reason(user: str, assistant: str, task: str, lang: str) -> str | None:
    if len(user) < 20 or len(assistant) < 60:
        return "quá_ngắn"
    if len(assistant) > 7000:
        return "quá_dài"
    low = assistant.lower()
    if any(low.startswith(b) for b in BANNED_OPENINGS):
        return "mở_bài_cấm"
    if PLACEHOLDER_PAT.search(assistant):
        return "còn_placeholder"
    if detect_lang(assistant) != lang:
        return f"sai_ngôn_ngữ({detect_lang(assistant)}≠{lang})"
    if task == "football_stats" and RE_DIGIT.search(assistant) and "[nguồn:" not in assistant and "[source:" not in assistant:
        return "thiếu_nguồn"
    return None


@dataclass
class Job:
    job_id: str
    task: str
    lang: str
    rel: str
    chunk_idx: int
    chunk: str
    variant: int


@dataclass
class GenConfig:
    corpus: list[Path]
    out: Path
    target: int = DEFAULT_TARGET
    backend: str = "extractive"
    model: str = "qwen2.5:7b"
    seed: int = 42
    vi_ratio: float = 0.60
    min_chunk: int = 400
    max_chunk: int = 1800
    max_variants: int = 4
    plan_factor: float = 1.35
    resume: bool = False
    dry_run: bool = False
    limit: int = 0


def run_generate(cfg: GenConfig, log: bool = True) -> dict[str, Any]:
    docs, _ = load_documents(cfg.corpus)
    chunks = build_chunks(docs, cfg.min_chunk, cfg.max_chunk)
    cfg.out.parent.mkdir(parents=True, exist_ok=True)
    deduper = Deduper(3)
    written = 0
    with cfg.out.open("w", encoding="utf-8") as fh:
        for c in chunks:
            sents = split_sentences(c.text)
            if len(sents) < 3:
                continue
            user = f"Tóm tắt và dựng khung nội dung từ tư liệu sau:\n\n{c.text}"
            assistant = f"HOOK\n{sents[0]}\n\nTHÂN\n" + "\n".join(f"- {clip_sentence(s)}" for s in sents[1:4])
            if reject_reason(user, assistant, "video_script", c.lang) is None and not deduper.seen(user, assistant):
                deduper.add(user, assistant)
                rec = {"messages": [
                    {"role": "system", "content": build_system(c.lang, "video_script")},
                    {"role": "user", "content": user},
                    {"role": "assistant", "content": assistant},
                ]}
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                written += 1
                if cfg.limit and written >= cfg.limit:
                    break
    return {"written": written, "docs": len(docs), "chunks": len(chunks)}


def cmd_self_test(_args: argparse.Namespace) -> int:
    print("SELF-TEST gen_sft.py")
    assert len(split_sentences("Đội chủ nhà ghi bàn phút 20. Hiệp hai ghi thêm hai bàn nữa!")) == 2
    assert detect_lang("Đây là câu tiếng Việt có dấu") == "vi"
    assert detect_lang("This is an English sentence") == "en"
    with tempfile.TemporaryDirectory() as tmp:
        cdir = Path(tmp) / "corpus"
        cdir.mkdir()
        sample = ("Phút 88 tỉ số là 1-1 trên sân nhà. Cầu thủ số 10 sút phạt đẹp mắt. " * 6)
        (cdir / "sample_vi.txt").write_text(sample, encoding="utf-8")
        (cdir / "sample_en.txt").write_text(("Minute 88 score is 1-1 at home. Number 10 scores a free kick. " * 6), encoding="utf-8")
        out = Path(tmp) / "sft.jsonl"
        res = run_generate(GenConfig(corpus=[cdir], out=out, target=20, min_chunk=100, max_chunk=800), log=False)
        assert res["written"] >= 2
        lines = out.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == res["written"]
    print("SELF-TEST OK")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gen_sft.py")
    sub = ap.add_subparsers(dest="cmd", required=True)

    gen = sub.add_parser("generate")
    gen.add_argument("--corpus", nargs="+", default=[])
    gen.add_argument("--out", default="training/sft.jsonl")
    gen.add_argument("--target", type=int, default=DEFAULT_TARGET)
    gen.add_argument("--backend", choices=("extractive", "ollama"), default="extractive")
    gen.add_argument("--model", default="qwen2.5:7b")
    gen.add_argument("--limit", type=int, default=0)

    st = sub.add_parser("self-test")
    st.set_defaults(func=cmd_self_test)

    args = ap.parse_args(argv)
    if args.cmd == "self-test":
        return cmd_self_test(args)
    if args.cmd == "generate":
        paths = [Path(p) for p in args.corpus] or [Path("data/corpus")]
        res = run_generate(GenConfig(corpus=paths, out=Path(args.out), target=args.target, backend=args.backend, model=args.model, limit=args.limit))
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
