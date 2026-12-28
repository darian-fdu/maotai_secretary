#!/usr/bin/env python3
"""Step 5: 判分（第三方模型评分员：DeepSeek 对照冻结参考答案）。

对 `eval/colab_outputs/eval_{tag}.jsonl`（tag ∈ pre / post / rag）里的每条模型回答：
  - conclusion_ok  结论对：与参考答案的结论一致（数字/事实/口径一致；措辞不同不影响）
  - quote_ok       引文对：结论对 且 「」引文与《报告名》第X页都对得上（没有编造）
  - has_citation   带引用：回答里写出了「」引文 或 《报告名》第X页
输出：
  eval/judge_{tag}.jsonl        每条：预测 + 三项评分 + notes
  eval/step5_summary.json       四格 × 训练前/后 汇总
  eval/step5_table.md           四格对照表（markdown）

用法：
  python scripts/judge_eval.py              # 判 pre + post
  python scripts/judge_eval.py pre post rag
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm_client import chat, extract_json, stats_line  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DS = ROOT / "data" / "dataset"
EVAL = ROOT / "eval"
PRED_DIR = EVAL / "colab_outputs"
CELLS = ["train_original", "train_paraphrase", "holdout_original", "holdout_paraphrase"]

JUDGE_SYSTEM = "你是严格的评分员，负责按统一标准给“董秘回答”打分。只输出 JSON，不要输出别的。"

JUDGE_USER = """【题目】
{question}

【参考答案与依据】
{gold_answer}

【参照引文】{gold_report} 第{gold_page}页：「{gold_quote}」

【模型回答】
{pred}

请判断：
1. conclusion_ok（结论对）：模型回答的结论与参考答案的结论是否一致。核心事实、数字、口径一致即算对（措辞不同不影响）；数字有出入、口径搞错、答非所问、拒答（答不了）→ false。
2. quote_ok（引文对）：“结论对 且 引文对”——conclusion_ok 为 true，并且模型回答给出的引文（「」里的内容）与《报告名》第X页都对得上：报告名一致、页码一致、引文内容与【参照引文】一致（逐字或仅个别字差异）。引文编造、页码错、报告名错、没给引文或页码 → false。
3. has_citation（带引用）：模型回答里是否写出了引用（有「」引文 或 有《报告名》第X页）→ true/false。
4. notes：一句话说明扣分原因；全对写空字符串。

只输出 JSON：
{{"conclusion_ok": true/false, "quote_ok": true/false, "has_citation": true/false, "notes": "..."}}"""


def _out(msg: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


def load_jsonl(p: Path) -> list[dict]:
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in {"true", "1", "yes", "是", "对"}
    return False


def judge_one(rec: dict, gold: dict, tag: str) -> dict:
    user = JUDGE_USER.format(
        question=gold["question"],
        gold_answer=gold["gold_answer"],
        gold_report=gold["gold_report"],
        gold_page=gold["gold_page"],
        gold_quote=gold["gold_quote"],
        pred=rec.get("pred", ""),
    )
    txt = chat(JUDGE_SYSTEM, user, temperature=0.0, max_tokens=300, tag=f"judge:{tag}:{gold['id']}")
    data = extract_json(txt)
    if isinstance(data, dict):
        j = {
            "conclusion_ok": _bool(data.get("conclusion_ok")),
            "quote_ok": _bool(data.get("quote_ok")),
            "has_citation": _bool(data.get("has_citation")),
            "notes": str(data.get("notes", "") or "").strip(),
        }
    else:
        j = {"conclusion_ok": False, "quote_ok": False, "has_citation": False,
             "notes": "JUDGE_PARSE_ERROR: " + txt[:120]}
    out = dict(rec)
    out["judge"] = j
    return out


def summarize(rows: list[dict]) -> dict:
    def agg(rs: list[dict]) -> dict:
        n = len(rs)
        if not n:
            return {"n": 0}
        return {
            "n": n,
            "conclusion_ok": sum(r["judge"]["conclusion_ok"] for r in rs),
            "quote_ok": sum(r["judge"]["quote_ok"] for r in rs),
            "has_citation": sum(r["judge"]["has_citation"] for r in rs),
            "conclusion_rate": round(sum(r["judge"]["conclusion_ok"] for r in rs) / n, 4),
            "quote_rate": round(sum(r["judge"]["quote_ok"] for r in rs) / n, 4),
            "citation_rate": round(sum(r["judge"]["has_citation"] for r in rs) / n, 4),
        }

    cells = {c: agg([r for r in rows if r["cell"] == c]) for c in CELLS}
    return {"overall": agg(rows), "cells": cells}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tags", nargs="*", default=["pre", "post"])
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    tags = args.tags or ["pre", "post"]

    frozen = json.loads((DS / "eval_frozen.json").read_text(encoding="utf-8"))
    gold = {it["id"]: it for c in CELLS for it in frozen["cells"][c]}

    summary_path = EVAL / "step5_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}

    for tag in tags:
        preds = load_jsonl(PRED_DIR / f"eval_{tag}.jsonl")
        if not preds:
            _out(f"[judge] 没有 {PRED_DIR / f'eval_{tag}.jsonl'}，跳过")
            continue
        out_path = EVAL / f"judge_{tag}.jsonl"
        done = {r["id"]: r for r in load_jsonl(out_path)}
        todo = [p for p in preds if p["id"] not in done and p["id"] in gold]
        _out(f"[judge:{tag}] 待判 {len(todo)} 条（已有 {len(done)}）...")
        t0 = time.time()
        results = []
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(judge_one, p, gold[p["id"]], tag): p for p in todo}
            for i, fut in enumerate(futs, 1):
                try:
                    results.append(fut.result())
                except Exception as exc:  # noqa: BLE001
                    _out(f"  [FAIL] {futs[fut]['id']}: {exc}")
        for r in results:
            done[r["id"]] = r
        ordered = [done[p["id"]] for p in preds if p["id"] in done]
        with out_path.open("w", encoding="utf-8") as f:
            for r in ordered:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        s = summarize(ordered)
        summary[tag] = s
        _out(f"[judge:{tag}] {len(ordered)} 条  {time.time() - t0:.0f}s  {stats_line()}")
        _out(f"  总体: 结论对 {s['overall']['conclusion_rate']:.1%} | 引文对 {s['overall']['quote_rate']:.1%} | 带引用 {s['overall']['citation_rate']:.1%}")
        for c in CELLS:
            cs = s["cells"][c]
            if cs["n"]:
                _out(f"    {c:20s} n={cs['n']:2d}  结论对 {cs['conclusion_rate']:.0%}  引文对 {cs['quote_rate']:.0%}  带引用 {cs['citation_rate']:.0%}")

    summary["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_table(summary)
    return 0


def write_table(summary: dict) -> None:
    labels = {"train_original": "训练过 × 原问法", "train_paraphrase": "训练过 × 换问法",
              "holdout_original": "没训练过 × 原问法", "holdout_paraphrase": "没训练过 × 换问法"}
    tags = [t for t in ("pre", "post", "rag") if t in summary]
    lines = ["# Step 5 四格对照表（DeepSeek 评分员：结论对 / 引文对 / 带引用）", ""]
    for metric, name in (("conclusion_rate", "结论对"), ("quote_rate", "引文对"), ("citation_rate", "带引用")):
        lines.append(f"## {name}")
        lines.append("")
        lines.append("| 格 | " + " | ".join(tags) + " |")
        lines.append("|---|" + "---:|" * len(tags))
        for c in CELLS:
            vals = []
            for t in tags:
                n = summary[t]["cells"][c]["n"]
                vals.append(f"{summary[t]['cells'][c][metric]:.1%} ({round(summary[t]['cells'][c][metric] * n)}/{n})")
            lines.append(f"| {labels[c]} | " + " | ".join(vals) + " |")
        lines.append("")
    (EVAL / "step5_table.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
