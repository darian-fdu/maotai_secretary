#!/usr/bin/env python3
"""Step 6: 交付物 —— 对照图、对照表 PNG、一页结论 PDF、三行提交文本。

产出（deliverables/）：
  fig_四格对照_结论对.png   分组条形图（4 格 × 训练前 / 训练后 / 知识库）
  四格对照表.png            三张指标表（结论对 / 引文对 / 带引用）渲染成图
  一页结论.pdf              A4 一页（python-docx 排版 → Word COM 导出）
  提交三行.txt              提交用三行文本

用法：
  python scripts/make_deliverables.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch
from docx import Document
from docx.shared import Cm, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
OUT = ROOT / "deliverables"
OUT.mkdir(parents=True, exist_ok=True)

# 调色板（dataviz 校验器通过：蓝/橙/青绿，亮色模式；aqua 对比度 WARN → 直接标数值 + 表格兜底）
C_PRE, C_POST, C_RAG = "#2a78d6", "#eb6834", "#1baf7a"
INK, INK2, SURFACE = "#0b0b0b", "#52514e", "#fcfcfb"
GRID = "#e4e3df"

CELLS = ["train_original", "train_paraphrase", "holdout_original", "holdout_paraphrase"]
LABELS = ["训练过 × 原问法", "训练过 × 换问法", "没训练过 × 原问法", "没训练过 × 换问法"]
TAGS = [("pre", "训练前"), ("post", "训练后"), ("rag", "知识库 + 同一个小模型")]
COLORS = {"pre": C_PRE, "post": C_POST, "rag": C_RAG}


def _font_prop():
    for name in ("Microsoft YaHei", "SimHei"):
        try:
            return font_manager.FontProperties(family=name)
        except Exception:
            continue
    return None


def setup_mpl():
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
    plt.rcParams["axes.unicode_minus"] = False


# ------------------------------------------------------------------ 图 1：分组条形图（结论对）
def make_fig(summary: dict) -> Path:
    setup_mpl()
    fig, ax = plt.subplots(figsize=(8.4, 4.7), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)

    n = len(CELLS)
    w = 0.25
    gap = 0.02
    for ti, (tag, tlabel) in enumerate(TAGS):
        vals = [summary[tag]["cells"][c]["conclusion_rate"] * 100 for c in CELLS]
        xs = [i + (ti - 1) * (w + gap) for i in range(n)]
        ax.bar(xs, vals, width=w, color=COLORS[tag], label=tlabel,
               edgecolor=SURFACE, linewidth=1.2, zorder=3)
        for x, v in zip(xs, vals):
            ax.text(x, v + 1.6, f"{v:.0f}%", ha="center", va="bottom", fontsize=8.5, color=INK)

    ax.set_xticks(range(n))
    ax.set_xticklabels(LABELS, fontsize=9.5, color=INK)
    ax.set_ylim(0, 100)
    ax.set_ylabel("结论对率（%）", fontsize=9, color=INK2)
    ax.tick_params(axis="y", labelsize=8, colors=INK2)
    ax.tick_params(axis="x", length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8, zorder=0)
    for s_ in ("top", "right", "left"):
        ax.spines[s_].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    fig.suptitle("四格对照：结论对率（104 道冻结题，DeepSeek 评分员）", fontsize=12, color=INK, y=0.985)
    leg = ax.legend(ncol=3, loc="lower center", bbox_to_anchor=(0.5, 1.01), frameon=False,
                    fontsize=8.6, handlelength=1.2, columnspacing=1.8)
    for t in leg.get_texts():
        t.set_color(INK2)
    fig.text(0.012, 0.018,
             "n：训练过×原问法 25 / 训练过×换问法 25 / 没训练过×原问法 27 / 没训练过×换问法 27。\n"
             "注：「没训练过」54 题里 17 题是通用会计政策（基座本来就会）；真正 2026 新事实的 37 题：训练前 0% → 训练后 13.5% → 知识库 75.7%。",
             fontsize=6.8, color=INK2, linespacing=1.5)
    fig.tight_layout(rect=(0, 0.115, 1, 0.955))
    out = OUT / "fig_四格对照_结论对.png"
    fig.savefig(out, facecolor=SURFACE)
    plt.close(fig)
    return out


# ------------------------------------------------------------------ 图 2：三张表渲染
def make_table_png(summary: dict) -> Path:
    setup_mpl()
    metrics = [("conclusion_rate", "结论对"), ("quote_rate", "引文对"), ("citation_rate", "带引用")]
    fig, axes = plt.subplots(3, 1, figsize=(8.4, 5.4), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    for ax, (metric, name) in zip(axes, metrics):
        ax.axis("off")
        cell_text = []
        for c in CELLS:
            row = [next(l for cc, l in zip(CELLS, LABELS) if cc == c)]
            for tag, _ in TAGS:
                cs = summary[tag]["cells"][c]
                row.append(f"{cs[metric] * 100:.1f}%  ({round(cs[metric] * cs['n'])}/{cs['n']})")
            cell_text.append(row)
        # 合计行
        row = ["合计（104 题）"]
        for tag, _ in TAGS:
            ov = summary[tag]["overall"]
            row.append(f"{ov[metric] * 100:.1f}%  ({round(ov[metric] * ov['n'])}/{ov['n']})")
        cell_text.append(row)

        tb = ax.table(cellText=cell_text, colLabels=["格", "训练前", "训练后", "知识库 + 同一个小模型"],
                      loc="center", cellLoc="center", colLoc="center")
        tb.auto_set_font_size(False)
        tb.set_fontsize(8.2)
        tb.scale(1, 1.22)
        for (r, c), cell in tb.get_celld().items():
            cell.set_edgecolor("#c9c8c2")
            cell.set_linewidth(0.6)
            if r == 0:
                cell.set_facecolor("#e9f1fb")
                cell.set_text_props(color=INK, fontweight="bold")
            elif r == len(cell_text):
                cell.set_facecolor("#f2f1ee")
                cell.set_text_props(color=INK, fontweight="bold")
            else:
                cell.set_facecolor("#ffffff")
            if c == 0 and r > 0:
                cell.set_text_props(color=INK, ha="left")
        ax.set_title(f"{name}", fontsize=10.5, color=INK, loc="left", pad=2)
    fig.suptitle("四格对照表（104 道冻结题；DeepSeek 评分员：结论对 / 引文对 / 带引用）", fontsize=11.5, color=INK, y=0.995)
    fig.tight_layout(rect=(0, 0, 1, 0.965), h_pad=0.35)
    out = OUT / "四格对照表.png"
    fig.savefig(out, facecolor=SURFACE)
    plt.close(fig)
    return out


# ------------------------------------------------------------------ 一页结论 PDF
def _set_run(run, size=None, bold=None, color=None, font="微软雅黑"):
    run.font.name = font
    r = run._element
    rPr = r.get_or_add_rPr()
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


def make_pdf(summary: dict, table_png: Path) -> Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.top_margin = sec.bottom_margin = Cm(0.95)
    sec.left_margin = sec.right_margin = Cm(1.25)

    def para(text="", size=9.5, bold=False, color="0B0B0B", align=None, space_after=2, space_before=0):
        p = doc.add_paragraph()
        pf = p.paragraph_format
        pf.space_after = Pt(space_after)
        pf.space_before = Pt(space_before)
        pf.line_spacing = 1.08
        if align is not None:
            p.alignment = align
        if text:
            r = p.add_run(text)
            _set_run(r, size=size, bold=bold, color=color)
        return p

    def add_bullet(text, size=9.0, space_after=1.2):
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(space_after)
        p.paragraph_format.line_spacing = 1.05
        p.paragraph_format.left_indent = Cm(0.55)
        p.paragraph_format.first_line_indent = Cm(-0.35)
        r = p.add_run(text)
        _set_run(r, size=size, color="0B0B0B")
        return p

    # 标题
    para("同一批财报：什么该建库，什么该微调？", size=16, bold=True, align=WD_ALIGN_PARAGRAPH.LEFT, space_after=1)
    para("贵州茅台「董秘」LoRA 微调 · 四格对照 + 知识库对照　｜　《学会使用大模型》第三周作业 · 方向 B · 2026-12-28",
         size=8.5, color="52514E", space_after=4)

    # 核心结论框（单元格表）
    tbl = doc.add_table(rows=1, cols=1)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    cell = tbl.cell(0, 0)
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.08
    r = p.add_run("一句话　")
    _set_run(r, size=9.5, bold=True, color="1F4E8C")
    r = p.add_run("2B 小模型 + 3 轮 LoRA 学会了「董秘怎么答」（带引用 81.7%→94.2%），没学会「答什么」"
                  "（训练过×原问法 结论对 4%→20%，引文对 0/104）；要事实对、要答没见过的 → 建库检索"
                  "（结论对 70.2%；2026 新事实 37 题 0%→13.5% vs 75.7%）。")
    _set_run(r, size=9.5, bold=False, color="0B0B0B")
    # 单元格底色
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), "EAF2FB")
    tcPr.append(shd)
    para("", size=2, space_after=0)

    # 做法
    para("怎么做", size=11, bold=True, color="1F4E8C", space_after=2)
    add_bullet("数据：贵州茅台 6 份定期报告 747 页 85.8 万字 → 2267 块（正文 454 / 表格 1813；表格按行列还原、报表带合并/母公司口径）；2026 半年报整份留出。")
    add_bullet("问答：同一 DeepSeek 三提示词（提问 → 作答 → 质检）；训练 350 条（人工抽检删 16 条）；冻结评测 104 题："
               "训练过×原问法 25 / 训练过×换问法 25 / 没训练过×原问法 27 / 没训练过×换问法 27。")
    add_bullet("微调：unsloth · Qwen3.5-2B（4bit）· LoRA r=16、3 轮、lr=2e-4 → 132 步、307 秒、loss 1.3272 → 0.6734。")
    add_bullet("判分：DeepSeek 评分员对照冻结参考答案，判「结论对 / 引文对 / 带引用」；知识库对照 = BM25 top-5 片段 + "
               "同一个未微调 Qwen3.5-2B。")

    # 表图
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.space_before = Pt(2)
    p.add_run().add_picture(str(table_png), width=Cm(15.6))

    # 发现
    para("三条发现", size=11, bold=True, color="1F4E8C", space_before=3, space_after=2)
    add_bullet("学会了「说法」：训练后回答稳定成三行式（结论 → 「」引文 → 《报告名》第X页），带引用 81.7%→94.2%；"
               "训练过的两格 结论对 +16pp / +20pp。")
    add_bullet("没记住「事实」：引文对 0/104（结论对的 32 条里仅 2 条页码对）；数字背串——把「125,619.78 万股 / "
               "每 10 股派 191.06 元 / 第 33 页」答成「123,879.61 万股 / 1.50 元 / 第 10 页」。")
    add_bullet("「没训练过」不全是不会：T2 的 54 题里 17 题是通用会计政策（基座本来就会）；真正 2026 新事实的 37 题："
               "训练前 0% → 训练后 13.5% → 知识库 75.7%。知识库 + 同一个小模型 结论对 70.2%，但引文对只有 14.4%"
               "（多来源引用、页码不精确）——有原文 ≠ 引用自动规范。")

    # 结论
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(3)
    p.paragraph_format.space_after = Pt(1)
    r = p.add_run("结论　")
    _set_run(r, size=10, bold=True, color="1F4E8C")
    r = p.add_run("稳定的风格 / 口径 / 格式 → 值得背进权重（SFT）；常更新的事实、长尾细节、需要溯源的数字 → 留在检索库（RAG）。"
                  "同一批财报：该建库的建库，微调只学得会口径。")
    _set_run(r, size=9.5, bold=False, color="0B0B0B")

    # 页脚
    para("交付：数据生成脚本与抽检记录 · 训练笔记本 · 对照表与一页结论　｜　仓库 maotai_secretary（Step 0–6）　｜　"
         "详细：docs/step2_抽检记录.md、step3_抽检记录.md、step5_结果与分析.md；eval/step5_summary.json",
         size=7.5, color="6B6A66", space_before=4)

    import tempfile
    tmp_dir = Path(tempfile.gettempdir())          # 短 ASCII 路径（Word COM 对长中文路径不稳定）
    tmp_docx = tmp_dir / "maotai_conclusion_tmp.docx"
    tmp_pdf = tmp_dir / "maotai_conclusion_tmp.pdf"
    doc.save(str(tmp_docx))

    import win32com.client
    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    word.DisplayAlerts = 0
    try:
        d = word.Documents.Open(str(tmp_docx))
        d.ExportAsFixedFormat(OutputFileName=str(tmp_pdf), ExportFormat=17)  # 17 = wdFormatPDF
        d.Close(False)
    finally:
        word.Quit()
    out_pdf = OUT / "一页结论.pdf"
    shutil.copyfile(tmp_pdf, out_pdf)
    tmp_docx.unlink(missing_ok=True)
    tmp_pdf.unlink(missing_ok=True)
    return out_pdf


def main() -> int:
    summary = json.loads((EVAL / "step5_summary.json").read_text(encoding="utf-8"))
    f1 = make_fig(summary)
    f2 = make_table_png(summary)
    pdf = make_pdf(summary, f2)

    three = OUT / "提交三行.txt"
    three.write_text(
        "方向B · 贵州茅台「董秘」LoRA：6 份财报 747 页 → 2267 块 → 350 条问答 → Qwen3.5-2B 4bit LoRA（r16·3轮·lr2e-4，132 步 307s loss 1.327→0.673）\n"
        "四格对照（结论对，训练前→训练后）：训练过×原问法 4%→20%，训练过×换问法 4%→24%，没训练过×原问法 37%→41%，"
        "没训练过×换问法 26%→37%；引文对 0%→0%，带引用 82%→94%\n"
        "对照「知识库 + 同一个 Qwen3.5-2B」结论对 70.2%（2026 新事实 37 题：13.5% vs 75.7%）：SFT 学会董秘口径与格式，事实/页码要靠建库检索\n",
        encoding="utf-8",
    )

    # 验证页数
    import pymupdf
    d = pymupdf.open(str(pdf))
    print("PDF pages:", d.page_count)
    for f in (f1, f2, pdf, three):
        print(" ", f.name, round(f.stat().st_size / 1024, 1), "KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
