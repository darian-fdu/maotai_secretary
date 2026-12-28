#!/usr/bin/env python3
"""Step 2: 抽取 + 切块 —— 贵州茅台 6 份定期报告 -> 逐页文本 + 知识块。

产出：
  data/raw_text/{stem}.jsonl    每页一行：{"page", "chars", "n_tables", "text"}（PDF 原始抽取文本）
  data/chunks/chunks.jsonl      全部知识块（每行一块）
  data/chunks/stats.md / .json  统计
缓存：
  data/cache/extract_{stem}.json  PyMuPDF 结构化抽取（行 + 表格），重切块时不必再跑 find_tables

切块规则（对照课件 p25/p29）：
  - 正文块：800 字/块、重合 120 字；同一节内可跨页（不跨节），
    正文内嵌 〔第X页〕 标记，块元数据 page–page_end 给出页码范围；
    每块带 公司/报告名/章节/页码/块号，正文前加一行上下文头【报告·第X节】。
  - 表格块：PyMuPDF find_tables 按行列还原，一行一条记录（" | " 分隔），
    表头随块重复；跨页续表沿用表名；
    财务报表（合并/母公司资产负债表/利润表/现金流量表/所有者权益变动表）把
    「表名 + 合并/母公司口径 + 单位」写进块，避免"合并/母公司口径混用"的翻车。

用法：
  python scripts/extract_chunks.py                 # 全部 6 份（有缓存则用缓存）
  python scripts/extract_chunks.py --force         # 忽略缓存重新抽取
  python scripts/extract_chunks.py --report 600519_2025_annual.pdf
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "data" / "reports"
MANIFEST = REPORTS_DIR / "manifest.csv"
RAW_DIR = ROOT / "data" / "raw_text"
CACHE_DIR = ROOT / "data" / "cache"
CHUNKS_DIR = ROOT / "data" / "chunks"

CHUNK_SIZE = 800   # 字/块（含上下文头）
OVERLAP = 120      # 正文块重合字数
MIN_TEXT_CHARS = 30  # 过短的正文块（封面残留等）丢弃
CACHE_VERSION = 1

# ---------- 识别用正则 ----------
HEADER_FURNITURE = re.compile(r"^贵州茅台酒股份有限公司\d{4}\s*年\s*半?年度报告$")
FOOTER_FURNITURE = re.compile(r"^\d+\s*/\s*\d+$")
DOTS = re.compile(r"\.{5,}|…{3,}|·{6,}")
SECTION_RE = re.compile(r"^(第[一二三四五六七八九十]+节)\s*(\S.*)?$")
STMT_RE = re.compile(r"^(合并|母公司)(资产负债表|利润表|现金流量表|所有者权益变动表)$")
# “单位：元”/“单位：万元币种：人民币”/“单位：人民币元”（须在行首/空白后，排除“编制单位：…”）
UNIT_RE = re.compile(r"(?:^|\s)单位[:：]\s*(\S+?)(?:\s*币种[:：]|$)")
# 像小标题的行（用于给普通表格找表名）
HEADING_LIKE_RE = re.compile(
    r"^(?:"
    r"[一二三四五六七八九十]+、"                       # 一、xxx
    r"|[（(][一二三四五六七八九十\d]+[)）]"           # （一） / (1)
    r"|[（(]?\d+[)）]?\s*[、.．]"                     # 1、 / (1). / 1.2 (rare)
    r"|[A-Za-z][.、．]\s*"                            # A. / D.
    r"|第[一二三四五六七八九十]+[章节]"
    r")"
)
NUM_CELL_RE = re.compile(r"^[（(]?[-−]?\d[\d,，]*(?:\.\d+)?[)）]?[%％]?$")
PAGE_MARK_RE = re.compile(r"〔第(\d+)页〕")
# 报表页上夹在标题与表格之间的版式行（不是正文）
STMT_NOISE_RE = re.compile(
    r"^(?:单位[:：]|币种[:：]|编制单位[:：]|"
    r"\d{4}\s*年\s*\d{1,2}\s*[—\-–~至]\s*\d{1,2}\s*月|"
    r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)"
)


def _out(msg: str = "") -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


# =====================================================================
# 1. 抽取（带缓存）
# =====================================================================
def _clean_cell(c) -> str:
    if c is None:
        return ""
    s = str(c).replace("\n", "")
    return re.sub(r"\s+", " ", s).strip()


def extract_report(pdf_path: Path, force: bool = False) -> dict:
    """PyMuPDF 抽取：每页的文本行（带坐标/字号）+ find_tables 表格。"""
    cache = CACHE_DIR / f"extract_{pdf_path.stem}.json"
    if cache.exists() and not force:
        obj = json.loads(cache.read_text(encoding="utf-8"))
        if obj.get("cache_version") == CACHE_VERSION:
            return obj

    t0 = time.time()
    doc = pymupdf.open(pdf_path)
    pages = []
    for pno, page in enumerate(doc, start=1):
        d = page.get_text("dict")
        lines = []
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            for l in b.get("lines", []):
                spans = [s for s in l["spans"] if s["text"].strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in l["spans"]).strip()
                size = max(s["size"] for s in spans)
                x0, y0, x1, y1 = l["bbox"]
                lines.append(
                    {
                        "x0": round(x0, 1), "y0": round(y0, 1),
                        "x1": round(x1, 1), "y1": round(y1, 1),
                        "size": round(size, 1), "text": text,
                    }
                )
        tables = []
        for tb in page.find_tables().tables:
            rows = [[_clean_cell(c) for c in r] for r in tb.extract()]
            rows = [r for r in rows if any(c for c in r)]
            if not rows:
                continue
            tables.append({"bbox": [round(v, 1) for v in tb.bbox], "rows": rows})
        pages.append(
            {
                "page": pno,
                "lines": lines,
                "tables": tables,
                "raw_text": page.get_text("text"),
            }
        )
    doc.close()
    obj = {"cache_version": CACHE_VERSION, "file": pdf_path.name, "pages": pages}
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    _out(f"[extract] {pdf_path.name}: {len(pages)} 页, {sum(len(p['tables']) for p in pages)} 张表, {time.time() - t0:.1f}s")
    return obj


def write_raw_text(ext: dict) -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    out = RAW_DIR / f"{Path(ext['file']).stem}.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for p in ext["pages"]:
            rec = {
                "page": p["page"],
                "chars": len(p["raw_text"]),
                "n_tables": len(p["tables"]),
                "text": p["raw_text"],
            }
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# =====================================================================
# 2. 从页面结构里识别：正文行 / 章节标题 / 报表 / 表格
# =====================================================================
def is_furniture(l: dict) -> bool:
    t = l["text"].strip()
    if FOOTER_FURNITURE.match(t) and l["y0"] > 735:
        return True
    if HEADER_FURNITURE.match(t) and l["y0"] < 60:
        return True
    return False


def is_toc_page(lines: list[dict]) -> bool:
    return sum(1 for l in lines if DOTS.search(l["text"])) >= 3


def detect_header_rows(rows: list[list[str]], max_rows: int = 4) -> int:
    """表头行数：开头若干行"没有纯数字单元格、也不是分组/小标题行"。
    - 单格行若在第一列（如 "流动资产："、"（一）营业收入的确认"）→ 数据区分组行，不算表头；
    - 单格行若第一列为空（如所有者权益变动表的 " | 归属于母公司所有者权益"）→ 多级表头续行，算表头。"""
    n = 0
    for i, row in enumerate(rows[:max_rows]):
        cells = [c.strip() for c in row]
        nonempty = [c for c in cells if c]
        if not nonempty:
            break
        if any(NUM_CELL_RE.match(c) for c in nonempty):
            break
        if len(nonempty) == 1 and cells[0] != "":
            break
        n += 1
    return n


def render_row(row: list[str]) -> str:
    return " | ".join(c.strip() for c in row).rstrip(" |")


CAPTION_NOISE_RE = re.compile(r"^(?:单位[:：]|币种[:：]|[√□]|适用|不适用|编制单位[:：]|\d{4}\s*年)")
BARE_NUM_RE = re.compile(r"^[（(]?[一二三四五六七八九十\dA-Za-z]+[)）]?[.、．]?$")


def _outside_tables(l: dict, tables: list[dict]) -> bool:
    cx, cy = (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2
    return not any(
        tb["bbox"][0] - 1 <= cx <= tb["bbox"][2] + 1 and tb["bbox"][1] - 1 <= cy <= tb["bbox"][3] + 1
        for tb in tables
    )


def _extend_caption(best: dict, lines: list[dict], tables: list[dict]) -> str:
    """小标题被拆成 "(一)" + 同行右侧文字 / 下一行文字 时拼回完整表名。"""
    t = re.sub(r"\s+", " ", best["text"]).strip()
    if not BARE_NUM_RE.match(t):
        return t
    parts = [t]
    for l in sorted(lines, key=lambda x: (x["y0"], x["x0"])):
        if l is best or is_furniture(l):
            continue
        s = l["text"].strip()
        if not s or l["x0"] <= best["x0"]:
            continue
        if l["y0"] < best["y0"] - 4 or l["y0"] > best["y0"] + 16:
            continue
        if not _outside_tables(l, tables):
            continue
        if CAPTION_NOISE_RE.match(s):
            break
        parts.append(s)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def find_caption_above(lines: list[dict], tables: list[dict], y_top: float) -> str | None:
    """同页、表格上方最近的“小标题”行（用于普通表格表名）。"""
    best = None
    for l in lines:
        if l["y0"] >= y_top - 2 or is_furniture(l):
            continue
        t = l["text"].strip()
        if not t or not HEADING_LIKE_RE.match(t):
            continue
        if not _outside_tables(l, tables):
            continue
        if best is None or l["y0"] > best["y0"]:
            best = l
    return _extend_caption(best, lines, tables) if best else None


def find_unit_above(lines: list[dict], y_top: float) -> str | None:
    """同页、表格上方 90px 内最近的“单位：X”。"""
    best = None
    for l in lines:
        if l["y0"] >= y_top - 2 or l["y0"] < y_top - 90 or is_furniture(l):
            continue
        m = UNIT_RE.search(l["text"])
        if m and (best is None or l["y0"] > best["y0"]):
            best = l
    if best is None:
        return None
    return UNIT_RE.search(best["text"]).group(1).strip()


# =====================================================================
# 3. 切块
# =====================================================================
def split_spans(body: str, target: int, overlap: int) -> list[tuple[int, int]]:
    """把一段正文按 target 字切块（返回 body 上的 [start, end) 区间），
    相邻块重合 overlap 字，尽量在句/行边界断开。"""
    n = len(body)
    if not n:
        return []
    if n <= target:
        return [(0, n)]
    spans: list[tuple[int, int]] = []
    start = 0
    while start < n:
        end = min(start + target, n)
        if end < n:
            lo = start + max(int(target * 0.5), 1)
            cut = max(body.rfind(ch, lo, end) for ch in "。！？；\n!?;")
            if cut >= lo:
                end = cut + 1
        spans.append((start, end))
        if end >= n:
            break
        ns = max(end - overlap, start + 1)
        m = re.search(r"[\n。！？；!?;]", body[ns:end])
        if m and ns + m.start() + 1 < end - 10:
            ns = ns + m.end()
        start = ns
    return spans


def _page_at(markers: list[tuple[int, int]], pos: int) -> int:
    """pos 位置所在的页码（markers 为按位置升序的 (pos, page)）。"""
    page = markers[0][1]
    for p, pg in markers:
        if p <= pos:
            page = pg
        else:
            break
    return page


def build_chunks(meta: dict, ext: dict) -> tuple[list[dict], dict]:
    """把一份报告的结构化抽取结果切成知识块。返回 (chunks, stats)。"""
    stem = Path(meta["file"]).stem
    report_title = meta["title"]          # 贵州茅台2025年年度报告
    company = meta["name"]                # 贵州茅台
    code = meta["code"]
    split = meta["split"]

    chunks: list[dict] = []
    seq = 0
    section = "前置部分"
    stmt: dict | None = None              # 当前财务报表状态
    last_heading_like = ""
    last_table_carry = None               # 上一张普通表格（判断跨页续表）
    stat_tables: dict[str, dict] = {}     # 报表 -> 统计
    n_pages = len(ext["pages"])
    text_buf: list[tuple[int, str]] = []  # 同一节内的正文流 (page, line)

    def flush_text() -> None:
        nonlocal text_buf
        if text_buf:
            emit_text_stream(text_buf)
            text_buf = []

    def add_chunk(kind: str, page: int, text: str, page_end: int | None = None, **extra) -> None:
        nonlocal seq
        seq += 1
        rec = {
            "chunk_id": f"{stem}#{seq:04d}",
            "chunk_no": seq,
            "company": company,
            "code": code,
            "report_file": meta["file"],
            "report_title": report_title,
            "report_year": int(meta["year"]),
            "report_period": meta["period"],
            "split": split,
            "section": section,
            "page": page,
            "page_end": page if page_end is None else page_end,
            "kind": kind,
            "n_chars": len(text),
        }
        rec.update(extra)
        rec["text"] = text
        chunks.append(rec)

    def emit_text_stream(buf: list[tuple[int, str]]) -> None:
        """正文流（同一节内可跨页）：按 800 字/块、重合 120 字切；
        每个页首插 〔第X页〕 标记，块元数据 page–page_end 给出页码范围。"""
        if not buf:
            return
        parts: list[str] = []
        markers: list[tuple[int, int]] = []
        pos = 0
        cur_page = None
        for pg, ln in buf:
            if pg != cur_page:
                mk = f"〔第{pg}页〕"
                markers.append((pos, pg))
                parts.append(mk)
                pos += len(mk) + 1
                cur_page = pg
            parts.append(ln)
            pos += len(ln) + 1
        body = "\n".join(parts)
        prefix = f"【{report_title}·{section}】"
        # -10 给“块首补页码标记”留余量，保证 n_chars <= 800
        budget = max(CHUNK_SIZE - len(prefix) - 1 - 10, 200)
        for s, e in split_spans(body, budget, OVERLAP):
            raw = body[s:e].strip()
            if len(raw) < MIN_TEXT_CHARS:
                continue
            ps = _page_at(markers, s)
            pe = _page_at(markers, max(e - 1, s))
            if not raw.startswith(f"〔第{ps}页〕"):
                raw = f"〔第{ps}页〕\n{raw}"
            add_chunk("text", ps, f"{prefix}\n{raw}", page_end=pe)

    def emit_table(rows: list[list[str]], header_n: int, header_rows: list[list[str]],
                   page: int, t_idx: int, label: str, continued: bool,
                   table_title: str | None, caliber: str | None, unit: str | None) -> None:
        desc_tail = f"｜单位：{unit}" if unit else ""
        descriptor = f"【表】{label}｜{report_title}·第{page}页·{section}{desc_tail}"
        header_lines = [render_row(r) for r in header_rows]
        data_lines = [render_row(r) for r in rows[header_n:]]
        # 行切块：每块都在开头重复 描述行 + 表头
        base = [descriptor] + header_lines
        base_len = sum(len(x) + 1 for x in base)
        parts: list[list[str]] = []
        cur = list(base)
        cur_len = base_len
        for rl in data_lines:
            if not rl:
                continue
            if cur_len + len(rl) + 1 <= CHUNK_SIZE:
                cur.append(rl)
                cur_len += len(rl) + 1
                continue
            if len(cur) > len(base):
                parts.append(cur)
                cur = list(base)
                cur_len = base_len
            if cur_len + len(rl) + 1 <= CHUNK_SIZE:
                cur.append(rl)
                cur_len += len(rl) + 1
            else:
                # 单行超长（如审计报告“关键审计事项”的大段文字格）：按句子边界切开，块块带表头
                for s, e in split_spans(rl, max(CHUNK_SIZE - base_len - 1, 120), 0):
                    piece = rl[s:e].strip()
                    if piece:
                        parts.append(list(base) + [piece])
                cur = list(base)
                cur_len = base_len
        if len(cur) > len(base) or not parts:
            parts.append(cur)

        table_id = f"{stem}-p{page:03d}-t{t_idx + 1}"
        for k, lines_part in enumerate(parts, start=1):
            text = "\n".join(lines_part)
            add_chunk(
                "table", page, text,
                table_id=table_id,
                table_title=table_title,
                caliber=caliber,
                unit=unit,
                continued=continued,
                table_part=k,
                table_parts_total=len(parts),
                table_header_rows=len(header_rows),
                table_data_rows=len(data_lines),
            )
        if table_title and caliber:
            st = stat_tables.setdefault(table_title, {"caliber": caliber, "pages": [], "chunks": 0})
            st["pages"].append(page)
            st["chunks"] += len(parts)

    # ---------------- 逐页处理 ----------------
    for page_obj in ext["pages"]:
        pno = page_obj["page"]
        lines = page_obj["lines"]
        tables = page_obj["tables"]
        if is_toc_page(lines):
            continue

        n = len(lines)
        consumed = [False] * n
        for i, l in enumerate(lines):
            if is_furniture(l):
                consumed[i] = True
        # 落在表格框里的文本行 = 表格内容（由表格块负责）
        def inside_table(l: dict) -> bool:
            cx, cy = (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2
            for tb in tables:
                x0, y0, x1, y1 = tb["bbox"]
                if x0 - 1 <= cx <= x1 + 1 and y0 - 1 <= cy <= y1 + 1:
                    return True
            return False

        for i, l in enumerate(lines):
            if not consumed[i] and inside_table(l):
                consumed[i] = True

        events: list[dict] = []

        # 章节标题（14pt 左右的大字："第一节" + 同行右侧标题）
        for i, l in enumerate(lines):
            if consumed[i]:
                continue
            t = l["text"].strip()
            if l["size"] >= 13 and SECTION_RE.match(t) and not DOTS.search(t):
                members = [j for j in range(n)
                           if not consumed[j] and abs(lines[j]["y0"] - l["y0"]) <= 3 and lines[j]["size"] >= 12.5]
                members.sort(key=lambda j: lines[j]["x0"])
                text = re.sub(r"\s+", " ", " ".join(lines[j]["text"].strip() for j in members)).strip()
                for j in members:
                    consumed[j] = True
                events.append({"kind": "heading", "y": l["y0"], "x": l["x0"], "text": text})

        # 财务报表标题行（合并/母公司 + 表名）
        for i, l in enumerate(lines):
            if consumed[i]:
                continue
            norm = re.sub(r"\s+", "", l["text"])
            m = STMT_RE.match(norm)
            if m:
                consumed[i] = True
                events.append({"kind": "stmt", "y": l["y0"], "x": l["x0"], "norm": norm})

        # 其余文本行
        for i, l in enumerate(lines):
            if consumed[i]:
                continue
            events.append({"kind": "text", "y": l["y0"], "x": l["x0"], "text": l["text"].strip()})

        # 表格
        for ti, tb in enumerate(tables):
            events.append({"kind": "table", "y": tb["bbox"][1], "x": tb["bbox"][0], "table": tb, "ti": ti})

        events.sort(key=lambda e: (e["y"], e["x"]))

        for ev in events:
            if ev["kind"] == "heading":
                flush_text()
                section = ev["text"]
                stmt = None
                last_heading_like = section
            elif ev["kind"] == "stmt":
                norm = ev["norm"]
                m = STMT_RE.match(norm)
                stmt = {"title": m.group(1) + m.group(2), "caliber": m.group(1), "unit": None, "header": None}
                last_heading_like = norm
            elif ev["kind"] == "text":
                t = ev["text"]
                if stmt is not None and HEADING_LIKE_RE.match(t) and not UNIT_RE.search(t):
                    stmt = None
                if stmt is not None:
                    if stmt["unit"] is None:
                        mu = UNIT_RE.search(t)
                        if mu:
                            stmt["unit"] = mu.group(1).strip()
                    if STMT_NOISE_RE.match(t):
                        continue
                if HEADING_LIKE_RE.match(t):
                    last_heading_like = re.sub(r"\s+", " ", t).strip()
                if t:
                    text_buf.append((pno, t))
            elif ev["kind"] == "table":
                tb = ev["table"]
                rows = tb["rows"]
                ti = ev["ti"]
                y_top = tb["bbox"][1]
                if stmt is not None:
                    # ---- 财务报表：表名 + 合并/母公司口径 + 单位 + 跨页续表沿用表头 ----
                    continued = stmt["header"] is not None
                    if not continued:
                        hn = detect_header_rows(rows) or 1
                        stmt["header"] = rows[:hn]
                        if stmt["unit"] is None:
                            stmt["unit"] = find_unit_above(lines, y_top)
                    else:
                        duplicated = 0
                        if rows and re.sub(r"\s+", "", rows[0][0]) in {"项目", "项目名称"}:
                            duplicated = detect_header_rows(rows)
                        stmt["header"] = stmt["header"]
                        rows = rows[duplicated:]
                        hn = 0
                    if stmt["unit"] is None:
                        stmt["unit"] = find_unit_above(lines, y_top)
                    unit = stmt["unit"]
                    label = f"{stmt['title']}（{stmt['caliber']}口径{'，续' if continued else ''}）"
                    header_rows = stmt["header"]
                    emit_table(rows, hn, header_rows, pno, ti, label, continued,
                               stmt["title"], stmt["caliber"], unit)
                    last_table_carry = None
                else:
                    # ---- 普通表格：找同一页上方最近的小标题作表名 ----
                    cap_above = find_caption_above(lines, tables, y_top)
                    unit = find_unit_above(lines, y_top)
                    continued = False
                    if cap_above:
                        caption = cap_above
                        last_heading_like = caption
                    elif last_table_carry and last_heading_like == last_table_carry["caption"]:
                        caption = last_table_carry["caption"]
                        continued = True
                    elif last_heading_like and (last_table_carry is None or last_heading_like != last_table_carry["caption"]):
                        caption = last_heading_like
                    else:
                        caption = last_table_carry["caption"] if last_table_carry else ""
                    hn = detect_header_rows(rows)
                    if hn == 0 and continued and last_table_carry:
                        header_rows = last_table_carry["header"]
                        hn = 0
                        rows_use = rows
                    else:
                        header_rows = rows[:hn]
                        rows_use = rows
                    if unit is None and continued and last_table_carry:
                        unit = last_table_carry["unit"]
                    label = caption + ("（续）" if continued else "")
                    emit_table(rows_use, hn, header_rows, pno, ti, label, continued,
                               caption, None, unit)
                    last_table_carry = {
                        "caption": caption, "header": header_rows, "unit": unit, "page": pno,
                    }

    flush_text()

    stats = {
        "report_file": meta["file"],
        "report_title": report_title,
        "split": split,
        "pages": n_pages,
        "chunks_total": len(chunks),
        "chunks_text": sum(1 for c in chunks if c["kind"] == "text"),
        "chunks_table": sum(1 for c in chunks if c["kind"] == "table"),
        "chars_total": sum(c["n_chars"] for c in chunks),
        "pages_covered": len({p for c in chunks for p in range(c["page"], c["page_end"] + 1)}),
        "sections": _count_by(chunks, "section"),
        "statement_tables": stat_tables,
    }
    return chunks, stats


def _count_by(chunks: list[dict], key: str) -> dict:
    out: dict = {}
    for c in chunks:
        out[c[key]] = out.get(c[key], 0) + 1
    return out


# =====================================================================
# 4. main
# =====================================================================
def load_manifest() -> list[dict]:
    with MANIFEST.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="忽略缓存重新做 PyMuPDF 抽取")
    ap.add_argument("--report", default=None, help="只处理某一份报告（文件名，如 600519_2025_annual.pdf）")
    args = ap.parse_args()

    metas = load_manifest()
    if args.report:
        metas = [m for m in metas if m["file"] == args.report or Path(m["file"]).stem == Path(args.report).stem]
        if not metas:
            _out(f"manifest 里没有 {args.report}")
            return 2

    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    all_chunks: list[dict] = []
    all_stats: list[dict] = []
    t0 = time.time()
    for meta in metas:
        pdf = REPORTS_DIR / meta["file"]
        ext = extract_report(pdf, force=args.force)
        write_raw_text(ext)
        chunks, stats = build_chunks(meta, ext)
        all_chunks.extend(chunks)
        all_stats.append(stats)
        lens = sorted(c["n_chars"] for c in chunks)
        _out(
            f"[chunks ] {meta['file']}: {stats['chunks_total']} 块"
            f"（正文 {stats['chunks_text']} / 表格 {stats['chunks_table']}），"
            f"中位 {lens[len(lens)//2]} 字, 最大 {lens[-1]} 字"
        )

    if args.report:
        # 单份模式：只写出这一份的临时文件，不动全局 chunks.jsonl
        out = CHUNKS_DIR / f"_dryrun_{Path(metas[0]['file']).stem}.jsonl"
        with out.open("w", encoding="utf-8") as f:
            for c in all_chunks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        _out(f"[dryrun] -> {out}")
        return 0

    with (CHUNKS_DIR / "chunks.jsonl").open("w", encoding="utf-8") as f:
        for c in all_chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    stats_all = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "chunk_size": CHUNK_SIZE,
        "overlap": OVERLAP,
        "reports": all_stats,
        "total": {
            "chunks": len(all_chunks),
            "text": sum(1 for c in all_chunks if c["kind"] == "text"),
            "table": sum(1 for c in all_chunks if c["kind"] == "table"),
            "train_chunks": sum(1 for c in all_chunks if c["split"] == "train"),
            "holdout_chunks": sum(1 for c in all_chunks if c["split"] == "holdout"),
            "chars": sum(c["n_chars"] for c in all_chunks),
        },
    }
    (CHUNKS_DIR / "stats.json").write_text(json.dumps(stats_all, ensure_ascii=False, indent=2), encoding="utf-8")
    write_stats_md(stats_all, all_chunks)
    _out(f"[done] {len(all_chunks)} 块 -> {CHUNKS_DIR / 'chunks.jsonl'}  ({time.time() - t0:.1f}s)")
    return 0


def write_stats_md(stats_all: dict, chunks: list[dict]) -> None:
    lens = sorted(c["n_chars"] for c in chunks)
    lines = [
        "# 切块统计（Step 2 自动生成）",
        "",
        f"- 生成时间：{stats_all['generated_at']}",
        f"- 切块规则：{stats_all['chunk_size']} 字/块、正文重合 {stats_all['overlap']} 字；正文块同节内可跨页（内嵌〔第X页〕标记），不跨节；"
        "表格块按行还原、每块重复表头，财务报表带合并/母公司口径与单位",
        f"- 总计：**{stats_all['total']['chunks']}** 块（正文 {stats_all['total']['text']} / 表格 {stats_all['total']['table']}；"
        f"训练 {stats_all['total']['train_chunks']} / 留出 {stats_all['total']['holdout_chunks']}）；"
        f"总字数 {stats_all['total']['chars']:,}",
        f"- 块长：中位 {lens[len(lens)//2]} 字，平均 {sum(lens)//len(lens)} 字，最大 {lens[-1]} 字，最小 {lens[0]} 字",
        "",
        "## 各报告",
        "",
        "| 报告 | split | 页数 | 块数 | 正文 | 表格 | 覆盖页 | 字数 |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for s in stats_all["reports"]:
        lines.append(
            f"| {s['report_title']} | {s['split']} | {s['pages']} | {s['chunks_total']} | "
            f"{s['chunks_text']} | {s['chunks_table']} | {s['pages_covered']} | {s['chars_total']:,} |"
        )
    lines += ["", "## 财务报表（合并/母公司口径）块数", ""]
    for s in stats_all["reports"]:
        lines.append(f"### {s['report_title']}")
        lines.append("")
        lines.append("| 报表 | 口径 | 页码 | 块数 |")
        lines.append("|---|---|---|---:|")
        for title, st in s["statement_tables"].items():
            pages = sorted(set(st["pages"]))
            pr = f"{pages[0]}" if len(pages) == 1 else f"{pages[0]}–{pages[-1]}"
            lines.append(f"| {title} | {st['caliber']} | {pr} | {st['chunks']} |")
        lines.append("")
    (CHUNKS_DIR / "stats.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
