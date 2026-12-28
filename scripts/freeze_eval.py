#!/usr/bin/env python3
"""冻结四格评测集（先冻结，再训练；训练前/后跑的都是这同一份题）。

四格：
  T1O  train_original    训练过的事实 × 原问法（= 训练集里的原题）
  T1P  train_paraphrase  训练过的事实 × 换问法（原题同义改写）
  T2O  holdout_original  没训练过的事实 × 原问法（2026 半年报的题）
  T2P  holdout_paraphrase 没训练过的事实 × 换问法

输出 data/dataset/eval_frozen.json：
  {"frozen_at", "seed", "counts", "cells": {cell: [item, ...]}}
  item = {id, cell, grid, question, gold_answer, gold_report, gold_page, gold_quote,
          chunk_id, source_qa_id, needs_number, original_question?}

用法：
  python scripts/freeze_eval.py
"""
from __future__ import annotations

import json
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm_client import chat, extract_json, stats_line  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DS = ROOT / "data" / "dataset"
CHUNKS = ROOT / "data" / "chunks" / "chunks.jsonl"
SEED = 20261228
N_T1 = 25  # 5 per report × 5 reports（用全部 29 条 holdout 作 T2）

PARA_SYSTEM = "你是中文改写助手：只换一种问法，不改变问题含义，也不改变所问的对象、时间口径和数字口径。"
PARA_USER = """【原问题】{question}
【参考原文】（只用于理解问题指向，不要改动所问对象）
{chunk_text}

请把上面的问题换一种问法，要求：
- 意思、所问对象、时间口径、数字口径与原问题完全一致；
- 换掉句式和用词，不要只是增删一两个字；不要出现"换一种问法""另一种说法"之类字样；
- 面向董秘的投资者提问，保持自然、具体的口吻；
- 原问题里的具体数字、日期、主体名称必须原样保留；
- 改写方向：{style}
- 只输出 JSON：{{"paraphrase": "改写后的问题"}}"""

STYLES = ["更口语、更简短一些", "用'请问……'开头，更正式一些", "换一个句式（例如把陈述前提挪到句尾）",
          "用'关于……，公司能否说明……'的句式", "从另一个角度切入但问的仍是同一件事"]


def _out(msg: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


def load_jsonl(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


PAGE_RE = re.compile(r"第\s*(\d+)\s*页")
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?%?")


WEAK_RE = re.compile(r"未列示|未填列|空白|未披露|未说明|未给出|无法|未列出|未进一步|仅将|仅提及|仅列示")


def is_clean_single_page(r: dict) -> bool:
    """答案只引用了单一页码、且与 gold_page 一致（便于评测判分）。"""
    pages = PAGE_RE.findall(r.get("answer", ""))
    return len(pages) == 1 and int(pages[0]) == r.get("gold_page")


def is_good_eval_item(r: dict) -> bool:
    """干净单页 + 不是"原文未披露/空白"式无实质结论的题。"""
    if not is_clean_single_page(r):
        return False
    concl = r.get("answer", "").split("原文：")[0]
    return not WEAK_RE.search(concl)


def valid_paraphrase(orig: str, para: str) -> bool:
    if not para or not para.strip():
        return False
    n = lambda s: re.sub(r"\s+", "", s)
    if n(orig) == n(para):
        return False
    if not (0.5 * len(orig) <= len(para) <= 2.2 * len(orig)):
        return False
    # 数字口径不变：原问题里出现的数字都要保留
    for tok in NUM_RE.findall(orig):
        if tok not in para:
            return False
    return True


def paraphrase_one(item: dict, chunk_text: str, orig_q: str) -> str | None:
    for attempt, style in enumerate(STYLES):
        user = PARA_USER.format(question=orig_q, chunk_text=chunk_text[:1600], style=style)
        txt = chat(PARA_SYSTEM, user, temperature=0.5, max_tokens=300,
                   tag=f"paraphrase:{item['id']}:{attempt}")
        data = extract_json(txt)
        para = ""
        if isinstance(data, dict):
            para = str(data.get("paraphrase", "")).strip()
        if not para:
            para = txt.strip().strip('"')
        if valid_paraphrase(orig_q, para):
            return para
    return None


def main() -> int:
    train = load_jsonl(DS / "train_qa.jsonl")
    holdout = load_jsonl(DS / "holdout_qa.jsonl")
    chunks = {c["chunk_id"]: c["text"] for c in load_jsonl(CHUNKS)}
    rng = random.Random(SEED)

    # ---- T1O：每份报告 5 条，优先单页引用的干净题 ----
    by_rep: dict[str, list[dict]] = {}
    for r in train:
        if is_good_eval_item(r):
            by_rep.setdefault(r["report_title"], []).append(r)
    t1o: list[dict] = []
    for rep in sorted(by_rep):
        cand = sorted(by_rep[rep], key=lambda x: x["qa_id"])
        rng.shuffle(cand)
        t1o.extend(cand[:5])
    t1o.sort(key=lambda r: r["qa_id"])
    _out(f"[T1O] 选 {len(t1o)} 条（干净候选池 {sum(len(v) for v in by_rep.values())}）")

    # ---- T2O：holdout 全部（去掉"未披露/空白"式弱题）----
    t2o = sorted(holdout, key=lambda x: x["qa_id"])
    t2o = [r for r in t2o if is_good_eval_item(r)] or t2o
    _out(f"[T2O] 选 {len(t2o)} 条")

    def base_item(i: int, prefix: str, cell: str, grid: str, r: dict) -> dict:
        return {
            "id": f"{prefix}-{i:02d}",
            "cell": cell,
            "grid": grid,
            "question": r["question"],
            "gold_answer": r["answer"],
            "gold_report": r["gold_report"],
            "gold_page": r["gold_page"],
            "gold_quote": r["gold_quote"],
            "chunk_id": r["chunk_id"],
            "source_qa_id": r["qa_id"],
            "needs_number": bool(r.get("needs_number") or re.search(r"\d", r["question"])),
        }

    cells: dict[str, list[dict]] = {
        "train_original": [base_item(i, "T1O", "train_original", "训练过×原问法", r)
                           for i, r in enumerate(t1o, 1)],
        "holdout_original": [base_item(i, "T2O", "holdout_original", "没训练过×原问法", r)
                             for i, r in enumerate(t2o, 1)],
    }

    # ---- 换问法（T1P / T2P）----
    tasks = []
    for cell_out, cell_in, prefix, grid in (
        ("train_paraphrase", "train_original", "T1P", "训练过×换问法"),
        ("holdout_paraphrase", "holdout_original", "T2P", "没训练过×换问法"),
    ):
        for it in cells[cell_in]:
            tasks.append((cell_out, prefix, grid, it))

    def work(t):
        cell_out, prefix, grid, it = t
        para = paraphrase_one(it, chunks[it["chunk_id"]], it["question"])
        return t, para

    _out(f"[paraphrase] 共 {len(tasks)} 条，并行生成...")
    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for i, (t, para) in enumerate(ex.map(work, tasks), start=1):
            if para is None:
                _out(f"  [WARN] 换问法失败: {t[3]['id']} {t[3]['question'][:40]}")
                continue
            cell_out, prefix, grid, it = t
            new = dict(it)
            new["id"] = it["id"].replace("T1O", "T1P").replace("T2O", "T2P")
            new["cell"] = cell_out
            new["grid"] = grid
            new["original_question"] = it["question"]
            new["question"] = para
            results.append(new)
            if i % 10 == 0 or i == len(tasks):
                _out(f"  {i}/{len(tasks)}  {stats_line()}")

    for cell_out in ("train_paraphrase", "holdout_paraphrase"):
        items = sorted([x for x in results if x["cell"] == cell_out], key=lambda x: x["id"])
        cells[cell_out] = items

    order = ["train_original", "train_paraphrase", "holdout_original", "holdout_paraphrase"]
    frozen = {
        "frozen_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seed": SEED,
        "note": "四格评测集：训练前/训练后/知识库对照都用这同一份，先冻结再训练（不得改动）",
        "counts": {k: len(cells[k]) for k in order},
        "cells": {k: cells[k] for k in order},
    }
    out = DS / "eval_frozen.json"
    out.write_text(json.dumps(frozen, ensure_ascii=False, indent=2), encoding="utf-8")
    with (DS / "eval_frozen.jsonl").open("w", encoding="utf-8") as f:
        for k in order:
            for it in cells[k]:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
    _out(f"[frozen] {frozen['counts']} -> {out}")

    # 预览换问法
    for k in ("train_paraphrase", "holdout_paraphrase"):
        for it in cells[k][:4]:
            _out(f"  {it['id']}: 原「{it['original_question'][:46]}」 → 换「{it['question'][:46]}」")
    return 0


if __name__ == "__main__":
    sys.exit(main())
