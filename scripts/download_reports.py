#!/usr/bin/env python3
"""Download 贵州茅台 (600519) annual & semi-annual reports from cninfo (巨潮资讯).

- Source: official disclosure site cninfo.com.cn (no login / no API key required).
- Files are saved to data/reports/*.pdf (git-ignored: 财报 PDF 不进仓库).
- A manifest (data/reports/manifest.csv) records title, date, URL, pages, text chars, sha256, split.

Usage:
    python scripts/download_reports.py            # download missing + rebuild manifest
    python scripts/download_reports.py --force    # re-download everything
    python scripts/download_reports.py --list     # only list candidates from cninfo
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

try:
    import pymupdf  # PyMuPDF
except ImportError:  # older name
    import fitz as pymupdf  # type: ignore

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "data" / "reports"
MANIFEST = REPORTS_DIR / "manifest.csv"

QUERY_URL = "https://www.cninfo.com.cn/new/hisAnnouncement/query"
STATIC_URL = "https://static.cninfo.com.cn/"

STOCK = {"code": "600519", "orgId": "gssh0600519", "name": "贵州茅台"}
CST = timezone(timedelta(hours=8))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Referer": "https://www.cninfo.com.cn/",
    "Accept": "*/*",
}

CATEGORY = {"annual": "category_ndbg_szsh", "semi": "category_bndbg_szsh"}
PERIOD_CN = {"annual": "年度报告", "semi": "半年度报告"}

# 6 reports: 5 for training, the newest semi-annual report held out entirely
# ("没训练过" set: T2 / four-grid unseen cells).
TARGETS = [
    (2023, "annual", "train"),
    (2024, "semi", "train"),
    (2024, "annual", "train"),
    (2025, "semi", "train"),
    (2025, "annual", "train"),
    (2026, "semi", "holdout"),
]

TITLE_RE = re.compile(r"^贵州茅台(\d{4})年(年度|半年度)报告$")


def _out(msg: str = "") -> None:
    """Print UTF-8 safely on Windows terminals."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    print(msg, flush=True)


def fetch_announcements(period: str, start: str = "2023-01-01", end: str = "2026-12-31"):
    """Return all cninfo announcements in one category (paginated)."""
    out, page = [], 1
    while True:
        data = {
            "pageNum": str(page),
            "pageSize": "30",
            "column": "sse",
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{STOCK['code']},{STOCK['orgId']}",
            "searchkey": "",
            "secDate": f"{start}~{end}",
            "tdate": "",
            "type": "",
            "category": CATEGORY[period] + ";",
            "trade": "",
            "seDate": "",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "true",
        }
        r = requests.post(QUERY_URL, data=data, headers=HEADERS, timeout=30)
        r.raise_for_status()
        js = r.json()
        batch = js.get("announcements") or []
        out.extend(batch)
        if len(out) >= int(js.get("totalAnnouncement") or 0) or not batch:
            break
        page += 1
        time.sleep(0.3)
    return out


def pick_exact(anns, year: int, period: str):
    """Pick the full report (not 摘要 / English / 更正) for a given year+period."""
    want_word = "年度" if period == "annual" else "半年度"  # m.group(2) is 年度 / 半年度
    hits = []
    for a in anns:
        title = re.sub(r"\s+", "", a.get("announcementTitle") or "")
        m = TITLE_RE.match(title)
        if not m:
            continue
        if int(m.group(1)) == year and m.group(2) == want_word:
            hits.append(a)
    if not hits:
        return None
    # prefer PDF, then the latest announcement id
    hits.sort(key=lambda a: (str(a.get("adjunctType", "")).upper() == "PDF", str(a.get("announcementId", ""))))
    return hits[-1]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inspect_pdf(path: Path) -> dict:
    doc = pymupdf.open(path)
    pages = doc.page_count
    chars = 0
    blank_pages = 0
    for pg in doc:
        t = pg.get_text().strip()
        chars += len(t)
        if len(t) < 10:
            blank_pages += 1
    doc.close()
    return {"pages": pages, "text_chars": chars, "near_blank_pages": blank_pages}


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(".pdf.part")
    with requests.get(url, headers=HEADERS, timeout=120, stream=True) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_content(1 << 16):
                if chunk:
                    f.write(chunk)
    if tmp.stat().st_size < 10_000:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"downloaded file too small: {url}")
    tmp.replace(dest)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="re-download existing PDFs")
    ap.add_argument("--list", action="store_true", help="list cninfo candidates and exit")
    args = ap.parse_args()

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    pool = {p: fetch_announcements(p) for p in ("annual", "semi")}
    if args.list:
        for p, anns in pool.items():
            _out(f"== {p} ({len(anns)}) ==")
            for a in anns:
                title = re.sub(r"\s+", "", a.get("announcementTitle") or "")
                if TITLE_RE.match(title) or "年度报告" in title or "半年度报告" in title:
                    _out(f"  {title} | {a.get('adjunctUrl')} | {a.get('adjunctSize')} KB")
        return 0

    rows = []
    for year, period, split in TARGETS:
        ann = pick_exact(pool[period], year, period)
        if ann is None:
            _out(f"[MISS] {year} {period}: no exact full-report announcement found")
            return 2
        title = re.sub(r"\s+", "", ann["announcementTitle"])
        dest = REPORTS_DIR / f"{STOCK['code']}_{year}_{period}.pdf"
        url = STATIC_URL + str(ann["adjunctUrl"]).lstrip("/")
        if args.force or not dest.exists():
            _out(f"[GET ] {title} -> {dest.name}")
            download(url, dest)
            time.sleep(0.5)
        else:
            _out(f"[SKIP] {title} (exists)")
        info = inspect_pdf(dest)
        pub = datetime.fromtimestamp(int(ann["announcementTime"]) / 1000, CST).strftime("%Y-%m-%d")
        rows.append(
            {
                "code": STOCK["code"],
                "name": STOCK["name"],
                "year": year,
                "period": period,
                "period_cn": PERIOD_CN[period],
                "title": title,
                "publish_date": pub,
                "announcement_id": ann["announcementId"],
                "url": url,
                "file": dest.name,
                "size_bytes": dest.stat().st_size,
                "pages": info["pages"],
                "text_chars": info["text_chars"],
                "near_blank_pages": info["near_blank_pages"],
                "sha256": sha256_of(dest),
                "split": split,
            }
        )

    rows.sort(key=lambda r: (r["year"], 0 if r["period"] == "semi" else 1))
    with MANIFEST.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    _out("\n== manifest ==")
    for r in rows:
        _out(
            f"  {r['file']:<24} {r['publish_date']}  {r['pages']:>4}页  "
            f"{r['text_chars']:>8,}字  空白页{r['near_blank_pages']:>3}  [{r['split']}]"
        )
    _out(f"manifest -> {MANIFEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
