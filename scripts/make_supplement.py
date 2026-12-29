#!/usr/bin/env python3
"""课程复核补充材料：问答生成步骤 + 逐条抽检记录 + 微调后/检索 实际回答对照。

产出（deliverables/）：
  抽检记录_492条.csv        492 条生成问答逐条：原报告、页码、问答、质检分、保留/剔除 + 理由
  抽检样例_50条.csv         随机抽 50 条人工抽检样例（46 通过 / 4 剔除）
  抽检记录.xlsx             上面两张表 + 分 sheet（保留训练/保留留出/质检剔除/人工剔除/冻结评测）
  补充_问答生成与抽检记录.pdf  生成步骤 + 三个提示词 + 抽检样例表 + 实际回答对照

用法：python scripts/make_supplement.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pandas as pd
from docx import Document
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

ROOT = Path(__file__).resolve().parents[1]
DS = ROOT / "data" / "dataset"
EVAL = ROOT / "eval"
OUT = ROOT / "deliverables"
sys.path.insert(0, str(ROOT / "scripts"))
from generate_qa import (  # noqa: E402
    local_check, quote_coverage, norm_text,
    QUESTIONS_SYSTEM, QUESTIONS_USER, ANSWER_SYSTEM, ANSWER_USER, QC_SYSTEM, QC_USER,
)


def load_jsonl(p: Path) -> list[dict]:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def one_line(s: str) -> str:
    return (s or "").replace("\n", " ⏎ ").strip()


# ------------------------------------------------------------------ 1) 逐条抽检表
def build_audit_tables():
    scored = load_jsonl(DS / "qa_scored.jsonl")
    dropped = load_jsonl(DS / "qa_dropped.jsonl")
    manual = json.loads((DS / "manual_drops.json").read_text(encoding="utf-8"))
    manual_all = {**manual.get("train", {}), **manual.get("holdout", {})}
    audit50 = json.loads((DS / "audit_sample50.json").read_text(encoding="utf-8"))
    a50_verdict = {x["qa_id"]: x for x in audit50["items"]}
    train_ids = {r["qa_id"] for r in load_jsonl(DS / "train_qa.jsonl")}
    hold_ids = {r["qa_id"] for r in load_jsonl(DS / "holdout_qa.jsonl")}
    dropped_ids = {r["qid"] for r in dropped}
    dropped_map = {r["qid"]: r for r in dropped}
    frozen = json.loads((DS / "eval_frozen.json").read_text(encoding="utf-8"))
    frozen_ids = {it["source_qa_id"] for c in frozen["cells"].values() for it in c}
    raw_qa = None

    rows = []
    for r in scored:
        qid = r["qid"]
        lc = local_check(r)
        q = r.get("qc", {})
        # 引文覆盖率（answer 里的「」引文 vs 块原文）
        cov = None
        ans = r.get("answer", "")
        if "「" in ans:
            import re
            qs = re.findall(r"「(.+?)」", ans, re.S)
            covs = [quote_coverage(x, norm_text(r.get("chunk_text", ""))) for x in qs]
            cov = round(min(covs), 2) if covs else None

        if qid in train_ids:
            verdict = "保留（训练集）"
        elif qid in hold_ids:
            verdict = "保留（留出集）"
        elif qid in manual_all:
            verdict = "剔除（人工抽检）"
        elif qid in dropped_ids:
            verdict = "剔除（质检过滤）"
        else:
            verdict = "?"

        if verdict.startswith("保留"):
            reason = "质检通过：有据2 / 自然1 / 可答 / 引文对 / 页码对；本地复核：引文覆盖率≥0.9、页码在块页码范围"
            if qid in a50_verdict:
                reason += "；随机 50 条抽检：通过"
        elif verdict.startswith("剔除（人工"):
            reason = "人工抽检剔除：" + manual_all[qid]
        else:
            issue = (q.get("issue") or "").strip()
            if not issue:
                issue = f"有据={q.get('grounded')} 自然={q.get('natural')} 可答={q.get('answerable')} 引文对={q.get('quote_ok')} 页码对={q.get('page_ok')}"
            reason = "质检未过：" + one_line(issue)

        rows.append({
            "qa_id": qid,
            "最终结论": verdict,
            "保留/剔除理由": reason,
            "原报告": r["report_title"],
            "页码": f"{r['page']}" if r["page"] == r["page_end"] else f"{r['page']}-{r['page_end']}",
            "章节": r["section"],
            "类型": "表格" if r["kind"] == "table" else "正文",
            "来源块chunk_id": r["chunk_id"],
            "问题": r["question"],
            "回答": one_line(ans),
            "引文": one_line(lc.get("quote", "")),
            "引文页码": lc.get("cited_page"),
            "引文覆盖率": cov,
            "质检_有据": q.get("grounded"),
            "质检_自然": q.get("natural"),
            "质检_可答": q.get("answerable"),
            "质检_引文对": q.get("quote_ok"),
            "质检_页码对": q.get("page_ok"),
            "质检说明": one_line(q.get("issue", "")),
            "随机50抽检": "是" if qid in a50_verdict else "",
            "随机50结论": (a50_verdict[qid]["verdict"] if qid in a50_verdict else ""),
            "进入冻结评测": "是" if qid in frozen_ids else "",
        })

    df = pd.DataFrame(rows)
    df.to_csv(OUT / "抽检记录_492条.csv", index=False, encoding="utf-8-sig")

    # 随机 50 条样例
    by_id = {r["qid"]: r for r in scored}
    s50 = []
    for i, x in enumerate(audit50["items"], 1):
        r = by_id[x["qa_id"]]
        concl = r["answer"].split("原文：")[0].replace("结论：", "").strip()
        s50.append({
            "序号": i,
            "qa_id": x["qa_id"],
            "原报告": r["report_title"],
            "页码": f"{r['page']}" if r["page"] == r["page_end"] else f"{r['page']}-{r['page_end']}",
            "问题": r["question"],
            "回答结论（节选）": concl[:90] + ("…" if len(concl) > 90 else ""),
            "人工抽检结论": "保留" if x["verdict"] == "pass" else "剔除",
            "理由": ("通过：引文、页码、结论与原文一致" if x["verdict"] == "pass" else x["note"]),
            "回答（全文）": one_line(r["answer"]),
        })
    df50 = pd.DataFrame(s50)
    df50.to_csv(OUT / "抽检样例_50条.csv", index=False, encoding="utf-8-sig")

    # Excel 多 sheet
    with pd.ExcelWriter(OUT / "抽检记录.xlsx", engine="openpyxl") as xw:
        df.to_excel(xw, sheet_name="全部492条", index=False)
        df[df["最终结论"].str.startswith("保留")].to_excel(xw, sheet_name="保留", index=False)
        df[df["最终结论"].str.contains("剔除（质检")].to_excel(xw, sheet_name="剔除_质检过滤", index=False)
        df[df["最终结论"].str.contains("剔除（人工")].to_excel(xw, sheet_name="剔除_人工抽检", index=False)
        df50.drop(columns=["回答（全文）"]).to_excel(xw, sheet_name="随机50条抽检", index=False)
    return df, df50


# ------------------------------------------------------------------ 2) 补充 PDF
def _set_run(run, size=None, bold=None, color=None, font="微软雅黑"):
    run.font.name = font
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.append(rFonts)
    rFonts.set(qn("w:eastAsia"), font)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color is not None:
        run.font.color.rgb = RGBColor.from_string(color)


def _shade(cell, fill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcPr.append(shd)


def make_pdf(df: pd.DataFrame, df50: pd.DataFrame) -> Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(1.25)
    sec.left_margin = sec.right_margin = Cm(1.35)

    def para(text="", size=9.3, bold=False, color="0B0B0B", before=0, after=2, align=None, indent=None):
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_before, pf.space_after = Pt(before), Pt(after)
        pf.line_spacing = 1.1
        if align is not None:
            p.alignment = align
        if indent is not None:
            pf.left_indent = Cm(indent)
        if text:
            r = p.add_run(text)
            _set_run(r, size=size, bold=bold, color=color)
        return p

    def heading(text, size=11.5):
        return para(text, size=size, bold=True, color="1F4E8C", before=5, after=2)

    def bullet(text, size=9.0, after=1.5):
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(after)
        p.paragraph_format.line_spacing = 1.08
        p.paragraph_format.left_indent = Cm(0.55)
        p.paragraph_format.first_line_indent = Cm(-0.35)
        r = p.add_run(text)
        _set_run(r, size=size)
        return p

    def code_block(text, size=7.6):
        for line in text.split("\n"):
            p = doc.add_paragraph()
            pf = p.paragraph_format
            pf.space_before, pf.space_after = Pt(0), Pt(0)
            pf.line_spacing = 1.0
            pf.left_indent = Cm(0.25)
            r = p.add_run(line if line else " ")
            _set_run(r, size=size, color="333333", font="Consolas")
        para("", size=2, after=1)

    def table(rows, header=True, widths=None, size=8.0, header_fill="E9F1FB"):
        t = doc.add_table(rows=len(rows), cols=len(rows[0]))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.style = "Table Grid"
        for i, row in enumerate(rows):
            for j, val in enumerate(row):
                c = t.cell(i, j)
                c.text = ""
                p = c.paragraphs[0]
                p.paragraph_format.space_after = Pt(0)
                p.paragraph_format.line_spacing = 1.0
                r = p.add_run(str(val))
                _set_run(r, size=size, bold=(i == 0 and header))
                if i == 0 and header:
                    _shade(c, header_fill)
                if widths:
                    c.width = Cm(widths[j])
        return t

    # ---------- 标题 ----------
    para("补充材料：问答生成步骤、逐条抽检记录与实际回答对照", size=16, bold=True, after=1)
    para("《学会使用大模型》第三周作业 · 方向 B · 贵州茅台「董秘」LoRA 微调 · 2026-12-29 补充", size=8.5, color="52514E", after=5)

    # ---------- 一、生成步骤 ----------
    heading("一、从财报原文到训练问答：生成步骤（全部脚本在仓库 scripts/，可复现）")
    para("流程：6 份定期报告 → 提取+切块 → 选块 → 提问 → 作答 → 质检 → 过滤 → 人工抽检 → 冻结评测集。"
         "同一 DeepSeek（deepseek-flash）用三个提示词分工（提问 / 作答 / 质检）；全程 1225 次调用，tokens 进 80.9 万 / 出 9.1 万。",
         size=9.0, after=3)

    rows = [
        ["步骤", "脚本 / 命令", "做什么", "产出"],
        ["0 下载", "scripts/download_reports.py", "巨潮资讯下载贵州茅台 6 份定期报告（2026 半年报整份留出）", "747 页 / 85.8 万字"],
        ["1 提取+切块", "scripts/extract_chunks.py", "逐页文本；表格按行列还原；800 字/块、重合 120 字；带公司/报告/章节/页码/块号；报表带合并/母公司口径", "2267 块（正文 454 / 表格 1813）"],
        ["2 选块", "scripts/generate_qa.py select", "训练 5 份报告各 30 块（15 正文 + 5 报表 + 10 普通表）+ 留出 14 块", "164 块（训练 150 / 留出 14）"],
        ["3 提问", "提示词①（scripts/generate_qa.py）", "投资者视角，每块 3 问，至少 1 个数字题", "492 问（数字题 266）"],
        ["4 作答", "提示词②", "董秘口径：结论 → 「」引原文 → 《报告名》第X页；答不了就写「答不了」", "492 答（答不了 86）"],
        ["5 质检", "提示词③", "有据 0/1/2、自然 0/1、answerable、quote_ok、page_ok", "有据 2=398 / 1=7 / 0=87；自然 1=402"],
        ["6 过滤", "generate_qa.py filter", "可答 & 有据=2 & 自然=1 & 引文对 & 页码对；本地复核：引文覆盖率≥0.9、页码在块页码范围", "395（训练 365 / 留出 30）"],
        ["7 人工抽检", "generate_qa.py audit + manual_drops.json", "全量数值复核 + 答非所问扫描 + 随机抽 50 条逐条核对（见第二节）", "删 15 + 1 → 训练 350 / 留出 29"],
        ["8 冻结评测", "scripts/freeze_eval.py", "四格 104 题先冻结再训练（原问法/换问法 × 训练过/没训练过）", "25 / 25 / 27 / 27"],
    ]
    table(rows, widths=[2.1, 4.4, 7.4, 3.6], size=7.6)
    para("复现命令（在仓库根目录）：python scripts/download_reports.py → python scripts/extract_chunks.py → "
         "python scripts/generate_qa.py all → python scripts/freeze_eval.py", size=8.3, before=2, after=1)
    para("相关文件：scripts/generate_qa.py（三个提示词全文、select / questions / answers / qc / filter / audit 子命令）；"
         "scripts/llm_client.py（DeepSeek 调用 + 磁盘缓存 data/cache/llm/，重跑不重复花钱）；scripts/freeze_eval.py；"
         "可读版 notebook：notebooks/step3_qa_generation.ipynb。", size=8.3, after=2)

    para("三个提示词（原文）", size=9.3, bold=True, color="1F4E8C", before=3, after=1)
    for title, sys_t, usr_t in [
        ("提示词① 提问（QUESTIONS_SYSTEM / QUESTIONS_USER）", QUESTIONS_SYSTEM, QUESTIONS_USER),
        ("提示词② 作答（ANSWER_SYSTEM / ANSWER_USER）", ANSWER_SYSTEM, ANSWER_USER),
        ("提示词③ 质检（QC_SYSTEM / QC_USER）", QC_SYSTEM, QC_USER),
    ]:
        para(title, size=8.3, bold=True, color="3465A4", before=1, after=0)
        code_block("SYSTEM: " + sys_t + "\nUSER:\n" + usr_t, size=6.9)

    # ---------- 二、逐条抽检记录 ----------
    heading("二、逐条抽检记录（可逐条复核）")
    para("逐条明细表：抽检记录_492条.csv（同时有 抽检记录.xlsx，另分 sheet：保留 / 剔除_质检过滤 / 剔除_人工抽检 / 随机50条抽检）。"
         "列：qa_id、最终结论、保留/剔除理由、原报告、页码、章节、类型、来源块chunk_id、问题、回答、引文、引文页码、引文覆盖率、"
         "质检五项（有据/自然/可答/引文对/页码对）、质检说明、是否随机50抽检、是否进入冻结评测。"
         "用 qa_id 或 chunk_id 可在 data/chunks 与 PDF 原文（第X页）逐条对照。", size=8.8, after=3)

    para("三层把关", size=9.3, bold=True, color="1F4E8C", before=2, after=1)
    bullet("① AI 质检（提示词③）：有据 0/1/2、自然 0/1、answerable、quote_ok、page_ok；过滤条件 = 可答 & 有据=2 & 自然=1 & 引文对 & 页码对。", size=8.8)
    bullet("② 本地复核（不依赖 LLM）：回答里的「」引文去标点/空白后逐字覆盖率≥0.9；回答写的页码必须落在来源块的 page–page_end 内。", size=8.8)
    bullet("③ 人工抽检：全量数值复核（20 条含推算数字 → 19 条复算正确、1 条 S137-Q2 错→删）；答非所问全量扫描（43 条含「无法/未说明/未披露…」→ 14 条纯推脱删）；"
           "随机抽 50 条（seed 20261228，每份报告 10 条）逐条核对 → 46 通过、4 剔除、0 条编造。", size=8.8)
    para("结果：492 条生成问答 → 质检过滤剔除 97 条 → 人工抽检再剔除 16 条（训练 15 + 留出 1）→ 最终训练 350 条 + 留出 29 条；"
         "另有 52 条进入冻结评测集（训练原题 25 + 留出原题 27）。"
         "样本量核对：350 + 29 + 97 + 16 = 492。", size=8.8, bold=True, after=3)

    para("随机抽 50 条人工抽检 · 样例（4 条剔除 + 11 条通过，节选；完整 50 条见 抽检样例_50条.csv）", size=9.0, bold=True, color="1F4E8C", after=2)
    drops50 = df50[df50["人工抽检结论"] == "剔除"]
    pass50 = df50[df50["人工抽检结论"] == "保留"].head(11)
    show = pd.concat([drops50, pass50])
    rows = [["qa_id", "原报告", "页码", "问题（节选）", "回答结论（节选）", "结论", "理由"]]
    for _, x in show.iterrows():
        rows.append([
            x["qa_id"], x["原报告"].replace("贵州茅台", ""), str(x["页码"]),
            (x["问题"][:34] + "…") if len(x["问题"]) > 34 else x["问题"],
            (x["回答结论（节选）"][:44] + "…") if len(x["回答结论（节选）"]) > 44 else x["回答结论（节选）"],
            x["人工抽检结论"],
            (x["理由"][:46] + "…") if len(x["理由"]) > 46 else x["理由"],
        ])
    table(rows, widths=[1.55, 2.6, 0.9, 3.6, 4.3, 0.95, 4.0], size=6.9)
    para("其余 442 条未抽中样本的逐条结论与理由（质检未过 / 人工剔除）也都写在 抽检记录_492条.csv 的「最终结论」「保留/剔除理由」两列里。",
         size=7.8, color="52514E", before=2)

    # ---------- 三、实际回答对照 ----------
    heading("三、实际回答对照：微调后 vs 同一个 Qwen3.5-2B + 检索（原样回答，节选）")
    para("微调后 = Qwen3.5-2B（4bit）LoRA：r=16、3 轮、lr=2e-4、132 步、307 秒、loss 1.3272 → 0.6734；"
         "检索 = 同一批 2267 块 BM25 检索 top-5 片段 + 同一个未微调 Qwen3.5-2B。判分：DeepSeek 评分员（结论对 / 引文对）。"
         "以下 5 例均出自 104 题冻结评测集（eval_frozen.json），回答未改写。", size=8.7, after=3)

    frozen = json.loads((DS / "eval_frozen.json").read_text(encoding="utf-8"))
    gold = {it["id"]: it for c in frozen["cells"].values() for it in c}
    post = {r["id"]: r for r in load_jsonl(EVAL / "judge_post.jsonl")}
    rag = {r["id"]: r for r in load_jsonl(EVAL / "judge_rag.jsonl")}

    def clip(s, n):
        s = " ".join(str(s).split())
        return s if len(s) <= n else s[:n] + "…"

    picks = [
        ("T1O-01", "训练过 × 原问法", "微调后背错了数字；检索照着原文答对，页码也对。"),
        ("T1P-11", "训练过 × 换问法", "换问法后微调能答对结论，但把「交易日」讲错、报告名/页码写错；检索逐字引对。"),
        ("T1O-23", "训练过 × 原问法", "SFT 赢的一例：微调答对了「不适用」但页码错；检索反而拒答。"),
        ("T2O-01", "没训练过 × 原问法", "没教过的 2026 半年报：微调答成「直线法」；检索结论对，但引用报告名/页码啰嗦不对。"),
        ("T1O-07", "训练过 × 原问法", "两边都翻车的一例：微调循环重复输出；检索列错金融工具。如实保留。"),
    ]
    for eid, tag, comment in picks:
        g = gold[eid]
        p, r = post[eid], rag[eid]
        para(f"【{eid}｜{tag}】", size=9.2, bold=True, color="1F4E8C", before=5, after=1)
        para("问：" + g["question"], size=8.5, after=1)
        para("参考：" + clip(g["gold_answer"], 130), size=8.2, color="41652A", after=1)
        para(f"微调后（结论{'✓' if p['judge']['conclusion_ok'] else '✗'} 引文{'✓' if p['judge']['quote_ok'] else '✗'}）：" + clip(p["pred"], 210),
             size=8.2, color="7A3B0E", after=1)
        para(f"检索后（结论{'✓' if r['judge']['conclusion_ok'] else '✗'} 引文{'✓' if r['judge']['quote_ok'] else '✗'}）：" + clip(r["pred"], 210),
             size=8.2, color="1E5C3A", after=1)
        para("判读：" + comment, size=8.2, color="52514E", after=1)

    para("文件：原始逐条判分 eval/judge_post.jsonl、eval/judge_rag.jsonl；汇总 eval/step5_summary.json；"
         "完整四格对照见 deliverables/四格对照表.png 与 一页结论.pdf。", size=7.8, color="6B6A66", before=3)

    # ---------- 保存 + Word COM ----------
    tmp_dir = Path(tempfile.gettempdir())
    tmp_docx = tmp_dir / "maotai_supplement_tmp.docx"
    tmp_pdf = tmp_dir / "maotai_supplement_tmp.pdf"
    doc.save(str(tmp_docx))
    import win32com.client
    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    try:
        d = word.Documents.Open(str(tmp_docx))
        d.ExportAsFixedFormat(OutputFileName=str(tmp_pdf), ExportFormat=17)
        d.Close(False)
    finally:
        word.Quit()
    out = OUT / "补充_问答生成与抽检记录.pdf"
    shutil.copyfile(tmp_pdf, out)
    tmp_docx.unlink(missing_ok=True)
    tmp_pdf.unlink(missing_ok=True)
    return out


def main() -> int:
    df, df50 = build_audit_tables()
    pdf = make_pdf(df, df50)
    import pymupdf
    d = pymupdf.open(str(pdf))
    print("supplement PDF pages:", d.page_count)
    for f in ["抽检记录_492条.csv", "抽检样例_50条.csv", "抽检记录.xlsx", "补充_问答生成与抽检记录.pdf"]:
        p = OUT / f
        print(" ", f, round(p.stat().st_size / 1024, 1), "KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
