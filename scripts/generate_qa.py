#!/usr/bin/env python3
"""Step 3: 造问答 + 质检（DeepSeek 三个提示词，同一模型分工）。

流水线（对照课件 p109–110）：
  select    选块：训练 5 份报告各 30 块（15 正文 + 5 报表 + 10 普通表），留出 2026 半年报 14 块
  questions 提问（投资者视角，每块 3 问，至少 1 个数字题）→ data/dataset/questions_raw.jsonl
  answers   作答（董秘：结论 → 引原文「」→ 依据《报告名》第X页）→ data/dataset/answers_raw.jsonl
  qc        质检（有据 0/1/2、自然 0/1、引文对、页码对）→ data/dataset/qa_scored.jsonl
  filter    过滤（answerable & grounded=2 & natural=1 & quote_ok & page_ok）+ 本地复核
            → data/dataset/train_qa.jsonl（训练用，只含 train split）
              data/dataset/holdout_qa.jsonl（2026 半年报留出，只用于 T2 评测题）
  all       依次跑 select → questions → answers → qc → filter

用法：
  python scripts/generate_qa.py all
  python scripts/generate_qa.py questions --workers 8
  python scripts/generate_qa.py filter --md   # 打印抽检候选
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llm_client import chat, extract_json, stats_line  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHUNKS = ROOT / "data" / "chunks" / "chunks.jsonl"
DS = ROOT / "data" / "dataset"
SEED = 20261228

# 选块数量
TRAIN_TEXT, TRAIN_STMT, TRAIN_GEN = 15, 5, 10     # 每份训练报告
HOLD_TEXT, HOLD_STMT, HOLD_GEN = 7, 4, 3          # 留出报告

# ------------------------------------------------------------------ 提示词
QUESTIONS_SYSTEM = (
    "你是一名长期跟踪白酒与消费行业的投资者（券商研究员），正在贵州茅台的业绩说明会或调研中向公司董秘提问。"
    "你只能就【原文】这一小段定期报告内容发问，问题必须能仅凭【原文】回答，不能依赖原文之外的信息。"
)

QUESTIONS_USER = """【报告】{report_title}
【原文】
{chunk_text}

请以投资者视角，针对上面这段原文写 3 个你会问董秘的问题，要求：
1. 3 个问题分别问这段原文里的不同要点；若原文含具体数字（金额、数量、比例、同比等），至少 1 个问题要问数字。
2. 每个问题都必须仅凭【原文】就能回答；原文没写的内容不要问。
3. 问题要具体、自然，像业绩会上真会问的问题；不要是非题（答案不能只是"是/否"）。
4. 问题里不要出现"上文""该段""本块""原文""第X页"等字样，也不要直接照抄原文整句。
5. 只输出 JSON 数组，格式：[{{"question": "问题文本", "needs_number": true 或 false}}, ...]"""

ANSWER_SYSTEM = (
    "你是贵州茅台酒股份有限公司的董事会秘书。你只依据给定的定期报告原文回答投资者提问，绝不使用原文之外的信息。\n"
    "回答格式固定为三行：\n"
    "结论：<一两句话直接回答>\n"
    "原文：「<逐字摘自原文的句子>」\n"
    "依据：《<报告名>》第<页码>页\n"
    "若原文确实无法回答该问题，只输出：答不了"
)

ANSWER_USER = """【原文】（〔第X页〕标记或块头「第X页」标明了每段内容所在页码）
{chunk_text}

【问题】{question}

请作答：
- 只依据【原文】，不得编造或推算；
- 先给结论，再引原文（用「」括起，逐字摘自原文，数字不要改），最后注明依据《{report_title}》第几页（以引文所在位置的页码标记为准）；
- 简洁，结论先行，不要啰嗦。"""

QC_SYSTEM = "你是严格的质检员。逐项核对【回答】是否忠实于【原文】。"

QC_USER = """【原文】
{chunk_text}

【问题】{question}

【回答】
{answer}

请检查：
A. answerable：回答是否不是"答不了"（能用原文回答）；
B. grounded（有据）：2=结论、引文、页码都能在原文中找到且数字一致；1=有小出入（措辞或数字略有差异、页码略偏，但结论有据）；0=编造、原文没有或数字明显错误；
C. natural：1=通顺自然、像董秘口吻；0=生硬或答非所问；
D. quote_ok：回答里「」引用的文字是否真的出现在【原文】中（引文对）；
E. page_ok：回答里写的《报告名》第X页是否与【原文】中该引文所在页码一致（页码对）。

只输出 JSON（不要输出别的）：
{{"answerable": true 或 false, "grounded": 0/1/2, "natural": 0/1, "quote_ok": true 或 false, "page_ok": true 或 false, "issue": "简短说明，没问题写空字符串"}}"""


# ------------------------------------------------------------------ 工具
def _out(msg: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


_PUNCT_RE = re.compile(r"[\s，。；：、,.;:!?！？\"“”'‘’（）()\[\]【】《》<>「」『』—\-–…·|｜]+")
_PAGE_MARK_RE = re.compile(r"〔第\d+页〕")


def norm_text(s: str) -> str:
    """归一化：去空白/标点/竖线/〔第X页〕标记，便于比对引文是否出自原文。"""
    s = _PAGE_MARK_RE.sub("", s or "")
    return _PUNCT_RE.sub("", s)


def quote_coverage(quote: str, chunk_norm: str) -> float:
    """引文字符按顺序能在原文里匹配上的比例（1.0 = 完全有据）。"""
    from difflib import SequenceMatcher
    qn = norm_text(quote)
    if not qn:
        return 1.0
    blocks = SequenceMatcher(None, qn, chunk_norm, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks) / len(qn)


# ------------------------------------------------------------------ select
def cmd_select(seed: int = SEED) -> None:
    chunks = load_jsonl(CHUNKS)
    train_reports = ["600519_2023_annual.pdf", "600519_2024_semi.pdf", "600519_2024_annual.pdf",
                     "600519_2025_semi.pdf", "600519_2025_annual.pdf"]
    holdout_report = "600519_2026_semi.pdf"
    rng = random.Random(seed)
    selected: list[dict] = []

    def pick(report: str, split: str, prefix: str, n_text: int, n_stmt: int, n_gen: int) -> None:
        sub = [c for c in chunks if c["report_file"] == report]
        texts = [c for c in sub if c["kind"] == "text" and c["n_chars"] >= 300 and c["section"] != "前置部分"]
        stmt = [c for c in sub if c["kind"] == "table" and c.get("caliber") and c.get("table_data_rows", 0) >= 4
                and c["n_chars"] >= 150]
        gen = [c for c in sub if c["kind"] == "table" and not c.get("caliber") and c.get("table_data_rows", 0) >= 4
               and c["n_chars"] >= 150 and c.get("table_title") and len(c["table_title"]) >= 4]
        rng.shuffle(texts)
        # 报表：优先不同表名（8 张里抽 5 张），每张抽 1 块
        by_title: dict[str, list[dict]] = {}
        for c in stmt:
            by_title.setdefault(c["table_title"], []).append(c)
        titles = sorted(by_title)
        rng.shuffle(titles)
        picked_stmt = []
        for t in titles[:n_stmt]:
            picked_stmt.append(rng.choice(by_title[t]))
        # 普通表：尽量不同 table_id
        by_tid: dict[str, list[dict]] = {}
        for c in gen:
            by_tid.setdefault(c["table_id"], []).append(c)
        tids = sorted(by_tid)
        rng.shuffle(tids)
        picked_gen = [rng.choice(by_tid[t]) for t in tids[:n_gen]]

        for c in texts[:n_text] + picked_stmt + picked_gen:
            selected.append({
                "select_id": "",
                "split": split,
                "chunk_id": c["chunk_id"],
                "report_file": c["report_file"],
                "report_title": c["report_title"],
                "year": c["report_year"],
                "period": c["report_period"],
                "section": c["section"],
                "page": c["page"],
                "page_end": c["page_end"],
                "kind": c["kind"],
                "table_title": c.get("table_title"),
                "caliber": c.get("caliber"),
                "unit": c.get("unit"),
                "n_chars": c["n_chars"],
            })

    for i, rep in enumerate(train_reports, start=1):
        pick(rep, "train", f"TR{i:02d}", TRAIN_TEXT, TRAIN_STMT, TRAIN_GEN)
    pick(holdout_report, "holdout", "HO01", HOLD_TEXT, HOLD_STMT, HOLD_GEN)

    # 编号 + 附上块原文（方便后续各阶段直接用）
    by_id = {c["chunk_id"]: c for c in chunks}
    for i, s in enumerate(selected, start=1):
        s["select_id"] = f"S{i:03d}"
        s["chunk_text"] = by_id[s["chunk_id"]]["text"]
    write_jsonl(DS / "selected_chunks.jsonl", selected)
    from collections import Counter
    _out(f"[select] {len(selected)} 块 -> {DS / 'selected_chunks.jsonl'}")
    _out(f"  by split/kind: {dict(Counter((s['split'], s['kind']) for s in selected))}")
    _out(f"  by report: {dict(Counter(s['report_file'] for s in selected))}")


# ------------------------------------------------------------------ questions
def cmd_questions(workers: int = 6, limit: int | None = None) -> None:
    selected = load_jsonl(DS / "selected_chunks.jsonl")
    if not selected:
        raise SystemExit("先跑 select")
    out_path = DS / "questions_raw.jsonl"
    done = {r["select_id"]: r for r in load_jsonl(out_path)}
    todo = [s for s in selected if s["select_id"] not in done or not done[s["select_id"]].get("questions")]
    if limit:
        todo = todo[:limit]

    def work(s: dict) -> dict:
        user = QUESTIONS_USER.format(report_title=s["report_title"], chunk_text=s["chunk_text"])
        text = chat(QUESTIONS_SYSTEM, user, temperature=0.3, max_tokens=900,
                    tag=f"questions:{s['select_id']}")
        data = extract_json(text)
        qs = []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    q = item.strip()
                    nn = bool(re.search(r"\d", q))
                elif isinstance(item, dict):
                    q = str(item.get("question", "")).strip()
                    nn = bool(item.get("needs_number", False))
                else:
                    continue
                if q:
                    qs.append({"question": q, "needs_number": bool(nn)})
        # 去掉完全重复的问题，最多 3 个
        uniq, seen = [], set()
        for q in qs:
            key = re.sub(r"\s+", "", q["question"])
            if key not in seen:
                seen.add(key)
                uniq.append(q)
        rec = dict(s)
        rec["questions"] = uniq[:3]
        rec["raw_response"] = None if uniq else text[:500]
        return rec

    _out(f"[questions] 待处理 {len(todo)} 块（已有 {len(done)}）...")
    t0 = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, s): s for s in todo}
        for i, fut in enumerate(as_completed(futs), start=1):
            s = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                _out(f"  [FAIL] {s['select_id']}: {exc}")
            if i % 20 == 0 or i == len(todo):
                _out(f"  {i}/{len(todo)}  {time.time() - t0:.1f}s  {stats_line()}")
    for r in results:
        done[r["select_id"]] = r
    ordered = [done[s["select_id"]] for s in selected if s["select_id"] in done]
    write_jsonl(out_path, ordered)
    n_q = sum(len(r["questions"]) for r in ordered)
    _out(f"[questions] {len(ordered)} 块 -> {n_q} 个问题 -> {out_path}")
    bad = [r["select_id"] for r in ordered if len(r["questions"]) == 0]
    if bad:
        _out(f"  ⚠ 没有解析出问题的块: {bad}")


# ------------------------------------------------------------------ answers
def cmd_answers(workers: int = 8, limit: int | None = None) -> None:
    qrows = load_jsonl(DS / "questions_raw.jsonl")
    tasks = []
    for r in qrows:
        for qi, q in enumerate(r["questions"], start=1):
            qid = f"{r['select_id']}-Q{qi}"
            tasks.append({
                "qid": qid, "select_id": r["select_id"], "qi": qi,
                "chunk_id": r["chunk_id"], "split": r["split"],
                "report_title": r["report_title"], "section": r["section"],
                "page": r["page"], "page_end": r["page_end"], "kind": r["kind"],
                "table_title": r.get("table_title"), "caliber": r.get("caliber"),
                "unit": r.get("unit"), "chunk_text": r["chunk_text"],
                "question": q["question"], "needs_number": q["needs_number"],
            })
    out_path = DS / "answers_raw.jsonl"
    done = {r["qid"]: r for r in load_jsonl(out_path)}
    todo = [t for t in tasks if t["qid"] not in done]
    if limit:
        todo = todo[:limit]

    def work(t: dict) -> dict:
        user = ANSWER_USER.format(chunk_text=t["chunk_text"], question=t["question"],
                                  report_title=t["report_title"])
        ans = chat(ANSWER_SYSTEM, user, temperature=0.1, max_tokens=800, tag=f"answer:{t['qid']}")
        rec = dict(t)
        rec["answer"] = ans.strip()
        return rec

    _out(f"[answers] 待处理 {len(todo)} 个问题（已有 {len(done)}）...")
    t0 = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, t): t for t in todo}
        for i, fut in enumerate(as_completed(futs), start=1):
            t = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                _out(f"  [FAIL] {t['qid']}: {exc}")
            if i % 30 == 0 or i == len(todo):
                _out(f"  {i}/{len(todo)}  {time.time() - t0:.1f}s  {stats_line()}")
    for r in results:
        done[r["qid"]] = r
    ordered = [done[t["qid"]] for t in tasks if t["qid"] in done]
    write_jsonl(out_path, ordered)
    _out(f"[answers] {len(ordered)} 条回答 -> {out_path}")


# ------------------------------------------------------------------ QC
def cmd_qc(workers: int = 8, limit: int | None = None) -> None:
    arows = load_jsonl(DS / "answers_raw.jsonl")
    out_path = DS / "qa_scored.jsonl"
    done = {r["qid"]: r for r in load_jsonl(out_path)}
    todo = [a for a in arows if a["qid"] not in done]
    if limit:
        todo = todo[:limit]

    def work(a: dict) -> dict:
        user = QC_USER.format(chunk_text=a["chunk_text"], question=a["question"], answer=a["answer"])
        txt = chat(QC_SYSTEM, user, temperature=0.0, max_tokens=500, tag=f"qc:{a['qid']}")
        data = extract_json(txt)
        rec = dict(a)
        if isinstance(data, dict):
            rec["qc"] = {
                "answerable": bool(data.get("answerable", False)),
                "grounded": int(data.get("grounded", 0)) if str(data.get("grounded", 0)).isdigit() else 0,
                "natural": int(data.get("natural", 0)) if str(data.get("natural", 0)).isdigit() else 0,
                "quote_ok": bool(data.get("quote_ok", False)),
                "page_ok": bool(data.get("page_ok", False)),
                "issue": str(data.get("issue", "") or "").strip(),
            }
        else:
            rec["qc"] = {"answerable": False, "grounded": 0, "natural": 0, "quote_ok": False,
                         "page_ok": False, "issue": "QC_PARSE_ERROR: " + txt[:120]}
        return rec

    _out(f"[qc] 待处理 {len(todo)} 条（已有 {len(done)}）...")
    t0 = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(work, a): a for a in todo}
        for i, fut in enumerate(as_completed(futs), start=1):
            a = futs[fut]
            try:
                results.append(fut.result())
            except Exception as exc:  # noqa: BLE001
                _out(f"  [FAIL] {a['qid']}: {exc}")
            if i % 30 == 0 or i == len(todo):
                _out(f"  {i}/{len(todo)}  {time.time() - t0:.1f}s  {stats_line()}")
    for r in results:
        done[r["qid"]] = r
    ordered = [done[a["qid"]] for a in arows if a["qid"] in done]
    write_jsonl(out_path, ordered)
    from collections import Counter
    c = Counter((r["qc"]["grounded"], r["qc"]["natural"], r["qc"]["answerable"]) for r in ordered)
    _out(f"[qc] {len(ordered)} 条 -> {out_path}")
    _out(f"  (grounded, natural, answerable): {c.most_common()}")


# ------------------------------------------------------------------ filter
ANSWER_PAGE_RE = re.compile(r"第\s*(\d+)(?:\s*[-–—~至]\s*(\d+))?\s*页")
QUOTE_RE = re.compile(r"「(.+?)」", re.S)
REPORT_RE = re.compile(r"《([^》]+)》")


def local_check(rec: dict) -> dict:
    """不依赖 LLM 的本地复核：引文是否在原文中、页码是否在块页码范围、格式是否合规。"""
    ans = rec.get("answer", "")
    out = {"parse_ok": False, "quote_local_ok": False, "page_local_ok": False,
           "quote": "", "cited_page": None, "cited_page_end": None, "cited_report": ""}
    if "答不了" in ans[:10]:
        out["parse_ok"] = True
        return out
    quotes = QUOTE_RE.findall(ans)
    pages = ANSWER_PAGE_RE.findall(ans)          # [(p1, p2 or '')]
    reports = REPORT_RE.findall(ans)
    if quotes:
        out["quote"] = quotes[0]
    if pages:
        p1, p2 = pages[-1]
        out["cited_page"] = int(p1)
        out["cited_page_end"] = int(p2) if p2 else int(p1)
    if reports:
        out["cited_report"] = reports[-1]
    if quotes and pages:
        out["parse_ok"] = True
    chunk_norm = norm_text(rec.get("chunk_text", ""))
    # 引文按「」可能多段；逐字覆盖率 ≥ 0.9 算引文对（容忍表格行用"；"串联、跨页标记等格式差异）
    if quotes:
        out["quote_local_ok"] = all(quote_coverage(q, chunk_norm) >= 0.9 for q in quotes)
    if out["cited_page"] is not None:
        out["page_local_ok"] = rec["page"] <= out["cited_page"] and out["cited_page_end"] <= rec["page_end"]
    return out


def cmd_filter() -> None:
    rows = load_jsonl(DS / "qa_scored.jsonl")
    kept, dropped = [], []
    for r in rows:
        qc = r.get("qc", {})
        lc = local_check(r)
        r = dict(r)
        r["local"] = lc
        ok_qc = (qc.get("answerable") and qc.get("grounded") == 2 and qc.get("natural") == 1
                 and qc.get("quote_ok") and qc.get("page_ok"))
        ok_local = lc["parse_ok"] and lc["quote_local_ok"] and lc["page_local_ok"]
        if ok_qc and ok_local:
            kept.append(r)
        else:
            r["drop_reason"] = ("qc" if not ok_qc else "") + (";local" if not ok_local else "")
            dropped.append(r)

    def to_train(r: dict) -> dict:
        qc2, lc = r.get("qc", {}), r["local"]
        return {
            "qa_id": r["qid"],
            "split": r["split"],
            "chunk_id": r["chunk_id"],
            "report_title": r["report_title"],
            "section": r["section"],
            "page": r["page"],
            "page_end": r["page_end"],
            "kind": r["kind"],
            "table_title": r.get("table_title"),
            "caliber": r.get("caliber"),
            "unit": r.get("unit"),
            "question": r["question"],
            "needs_number": r.get("needs_number", False),
            "answer": r["answer"],
            "gold_quote": lc.get("quote", ""),
            "gold_page": lc.get("cited_page"),
            "gold_report": lc.get("cited_report", ""),
            "qc": qc2,
        }

    train = [to_train(r) for r in kept if r["split"] == "train"]
    holdout = [to_train(r) for r in kept if r["split"] == "holdout"]
    # 过滤后的原始版；再经 audit（人工抽检删除）得到最终 train_qa.jsonl / holdout_qa.jsonl
    write_jsonl(DS / "train_qa_raw.jsonl", train)
    write_jsonl(DS / "holdout_qa_raw.jsonl", holdout)
    write_jsonl(DS / "qa_dropped.jsonl", dropped)

    from collections import Counter
    _out(f"[filter] 总 {len(rows)} → 留 {len(kept)}（训练 {len(train)} / 留出 {len(holdout)}），丢 {len(dropped)}")
    _out(f"  dropped reasons: {Counter(d.get('drop_reason') for d in dropped).most_common()}")
    _out(f"  train by report: {Counter(r['report_title'] for r in train).most_common()}")
    _out(f"  train by kind: {Counter(r['kind'] for r in train).most_common()}")
    _out(f"  train numeric: {sum(1 for r in train if r['needs_number'] or re.search(r'\d', r['question']))}")


def cmd_audit() -> None:
    """人工抽检删除（manual_drops.json：{"train": {qid: reason}, "holdout": {...}}）
    → 最终 train_qa.jsonl / holdout_qa.jsonl。"""
    drops_path = DS / "manual_drops.json"
    drops = json.loads(drops_path.read_text(encoding="utf-8")) if drops_path.exists() else {}
    for split, raw_name, final_name in (("train", "train_qa_raw.jsonl", "train_qa.jsonl"),
                                         ("holdout", "holdout_qa_raw.jsonl", "holdout_qa.jsonl")):
        rows = load_jsonl(DS / raw_name)
        d = drops.get(split, {})
        keep = [r for r in rows if r["qa_id"] not in d]
        write_jsonl(DS / final_name, keep)
        _out(f"[audit] {final_name}: {len(rows)} → {len(keep)}（人工删 {len(rows) - len(keep)}）")
    all_drops = {**drops.get("train", {}), **drops.get("holdout", {})}
    with (DS / "manual_drops_applied.jsonl").open("w", encoding="utf-8") as f:
        for qid, reason in all_drops.items():
            f.write(json.dumps({"qa_id": qid, "reason": reason}, ensure_ascii=False) + "\n")


def cmd_all(workers: int) -> None:
    cmd_select()
    cmd_questions(workers=workers)
    cmd_answers(workers=workers)
    cmd_qc(workers=workers)
    cmd_filter()
    cmd_audit()


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("select"); p.add_argument("--seed", type=int, default=SEED)
    for name in ("questions", "answers", "qc"):
        p = sub.add_parser(name)
        p.add_argument("--workers", type=int, default=8)
        p.add_argument("--limit", type=int, default=None)
    sub.add_parser("filter")
    sub.add_parser("audit")
    p = sub.add_parser("all"); p.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if args.cmd == "select":
        cmd_select(seed=args.seed)
    elif args.cmd == "questions":
        cmd_questions(workers=args.workers, limit=args.limit)
    elif args.cmd == "answers":
        cmd_answers(workers=args.workers, limit=args.limit)
    elif args.cmd == "qc":
        cmd_qc(workers=args.workers, limit=args.limit)
    elif args.cmd == "filter":
        cmd_filter()
    elif args.cmd == "audit":
        cmd_audit()
    elif args.cmd == "all":
        cmd_all(workers=args.workers)
    return 0


if __name__ == "__main__":
    sys.exit(main())
