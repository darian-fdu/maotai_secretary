#!/usr/bin/env python3
"""Step 5 对照：A 的知识库（BM25 检索） + 同一个 Qwen3.5-2B（未微调基座）。

对冻结评测集 104 题：
  1. 用 BM25（jieba 分词，字段：块原文）从全部 2267 个块里检索 top-5 片段；
     加轻量加权：题目提到的年份/报告期（半年报/年报）/大数字与块匹配时加权。
  2. 拼成 RAG prompt（system：董秘口径，只依据检索片段；user：片段 + 问题）
  3. 写 eval/rag_prompts.jsonl → 在 Colab 上用同一个 Qwen3.5-2B 基座生成 → eval_rag.jsonl

用法：
  python scripts/build_rag_prompts.py            # 生成 rag_prompts.jsonl + 召回率统计
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHUNKS = ROOT / "data" / "chunks" / "chunks.jsonl"
FROZEN = ROOT / "data" / "dataset" / "eval_frozen.json"
OUT = ROOT / "eval" / "rag_prompts.jsonl"

TOP_K = 5
BOOST_YEAR = 0.35
BOOST_PERIOD = 0.15
BOOST_NUM = 0.3

SYSTEM_RAG = (
    "你是贵州茅台酒股份有限公司的董事会秘书。下面给你从公司定期报告中检索到的若干原文片段"
    "（每段带《报告名》和〔第X页〕页码标记）。请只依据这些片段回答投资者的提问："
    "先给结论，再逐字引用片段中的原文（用「」括起），最后注明依据《报告名》第X页；"
    "若片段中没有依据，就如实回答答不了。"
)


def _out(msg: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


def tokenize(s: str) -> list[str]:
    import jieba
    jieba.setLogLevel(20)
    return [t for t in jieba.lcut_for_search(s) if t.strip()]


def main() -> int:
    from rank_bm25 import BM25Okapi

    chunks = [json.loads(l) for l in CHUNKS.read_text(encoding="utf-8").splitlines() if l.strip()]
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    cells = list(frozen["cells"].keys())
    items = [(cell, it) for cell in cells for it in frozen["cells"][cell]]

    corpus = [tokenize(c["text"]) for c in chunks]
    bm25 = BM25Okapi(corpus)

    # 预计算：每块的“去空格去逗号”文本，用于数字命中加权
    flat = [c["text"].replace(" ", "").replace("\n", "").replace(",", "") for c in chunks]

    ranks = []
    out_rows = []
    ctx_lens = []
    for cell, it in items:
        q = it["question"]
        sc = bm25.get_scores(tokenize(q))

        # --- 轻量加权 ---
        yrs = set(re.findall(r"(20\d{2})\s*年", q))
        if yrs:
            for i, c in enumerate(chunks):
                if str(c["report_year"]) in yrs:
                    sc[i] *= 1 + BOOST_YEAR
        if ("半年度" in q) or ("半年报" in q) or ("6月30日" in q):
            for i, c in enumerate(chunks):
                if c["report_period"] == "semi":
                    sc[i] *= 1 + BOOST_PERIOD
        elif ("年度" in q) or ("12月31日" in q):
            for i, c in enumerate(chunks):
                if c["report_period"] == "annual":
                    sc[i] *= 1 + BOOST_PERIOD
        qnums = {x.replace(",", "").rstrip(".") for x in re.findall(r"\d[\d,]*(?:\.\d+)?", q.replace(" ", ""))}
        qnums = {x for x in qnums if len(x) >= 3}
        if qnums:
            for i in range(len(chunks)):
                hits = sum(1 for x in qnums if x in flat[i])
                if hits:
                    sc[i] *= 1 + BOOST_NUM * min(hits, 4)

        top = sc.argsort()[::-1][:TOP_K]
        top_ids = [chunks[i]["chunk_id"] for i in top]
        r = top_ids.index(it["chunk_id"]) + 1 if it["chunk_id"] in top_ids else 99
        ranks.append(r)

        context = "\n\n".join(chunks[i]["text"] for i in top)
        ctx_lens.append(len(context))
        user = f"【检索到的原文片段】\n{context}\n\n【投资者提问】{q}"
        out_rows.append({
            "id": it["id"], "cell": it["cell"], "grid": it["grid"], "question": q,
            "system": SYSTEM_RAG, "user": user,
            "retrieved": [{"chunk_id": chunks[i]["chunk_id"], "report": chunks[i]["report_title"],
                           "page": chunks[i]["page"], "kind": chunks[i]["kind"]} for i in top],
        })

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as f:
        for r in out_rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    rec1 = sum(1 for r in ranks if r == 1)
    rec3 = sum(1 for r in ranks if r <= 3)
    rec5 = sum(1 for r in ranks if r <= 5)
    rec10 = sum(1 for r in ranks if r <= 10)
    _out(f"[rag] {len(out_rows)} 题 -> {OUT}")
    _out(f"  gold 块在检索结果中的位置: top1 {rec1} | top3 {rec3} | top5 {rec5} | top10 {rec10} | miss {sum(1 for r in ranks if r > 10)}")
    _out(f"  context 长度: 中位 {sorted(ctx_lens)[len(ctx_lens)//2]} 字, 最大 {max(ctx_lens)} 字")
    return 0


if __name__ == "__main__":
    sys.exit(main())
