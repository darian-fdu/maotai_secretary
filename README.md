# 贵州茅台「董秘」：财报问答 LoRA 微调

> 《学会使用大模型》第三周作业 · 方向 B（深度四·SFT 微调）

**一句话目标**：同一批财报，什么问题该建库、什么问题该微调——用「训练过/没训练过 × 原问法/换问法」四格对照，再加「A 的知识库 + 同一个小模型」把它量出来。

## 进度

- [x] **Step 0 立项**：目录、`git`、`.gitignore`（`.env` 与 PDF 不入库）
- [x] **Step 1 选公司、下财报**：贵州茅台 600519，6 份定期报告（5 份训练 + 1 份整份留出）
- [x] **Step 2 提取 + 切块**：2267 块（正文 454 / 表格 1813）；800 字/块、重合 120 字；表格按行还原，报表带「合并/母公司口径」；抽检见 [`docs/step2_抽检记录.md`](docs/step2_抽检记录.md)
- [x] **Step 3 造问答 + 质检 + 人工抽检**：164 块 → 492 问 → 质检留 395 → 人工抽检删 16 → **训练 350 / 留出 29**；四格评测集已冻结（25 / 25 / 27 / 27），见 [`docs/step3_抽检记录.md`](docs/step3_抽检记录.md)
- [ ] **Step 4 LoRA 微调**（Colab 免费 T4，Qwen3.5-2B 4bit + LoRA）
- [ ] **Step 5 四格对照 + 「知识库 + 同一个小模型」对照**
- [ ] **Step 6 一页结论 PDF + 截图 + 提交**

## 数据：贵州茅台 6 份定期报告

来源：巨潮资讯网（cninfo.com.cn，上交所指定信息披露网站）。**PDF 不进仓库**，用脚本重新下载：

```bash
python scripts/download_reports.py          # 下载缺失的 PDF 并重建 manifest
python scripts/download_reports.py --list   # 只列出 cninfo 上的候选公告
```

| 文件 | 类型 | 披露日期 | 页数 | 提取字数 | 用途 |
|---|---|---:|---:|---:|---|
| `600519_2023_annual.pdf` | 2023 年年度报告 | 2024-04-03 | 143 | 168,653 | 训练 |
| `600519_2024_semi.pdf` | 2024 年半年度报告 | 2024-08-09 | 105 | 129,669 | 训练 |
| `600519_2024_annual.pdf` | 2024 年年度报告 | 2025-04-03 | 143 | 175,500 | 训练 |
| `600519_2025_semi.pdf` | 2025 年半年度报告 | 2025-08-13 | 103 | 111,565 | 训练 |
| `600519_2025_annual.pdf` | 2025 年年度报告 | 2026-04-17 | 143 | 154,457 | 训练 |
| `600519_2026_semi.pdf` | 2026 年半年度报告 | 2026-08-15 | 110 | 117,782 | **留出（没训练过）** |

- 6 份共 **747 页、约 85.8 万字**；均带文字层（近空白页 0）。
- 留出规则：**整份 2026 年半年度报告不进训练**，用来出「没训练过的事实 × 原问法/换问法」两格题。
- 完整元数据（公告 id、URL、sha256）见 [`data/reports/manifest.csv`](data/reports/manifest.csv)。

## 提取 + 切块（Step 2）

```bash
python scripts/extract_chunks.py                 # 抽取 + 切块全部 6 份（有缓存，~1 秒）
python scripts/extract_chunks.py --force         # 忽略缓存重新抽取（~55 秒）
python scripts/extract_chunks.py --report 600519_2025_annual.pdf   # 只跑一份
```

产出（均在 `.gitignore` 里，可随时重跑脚本重建）：

- `data/raw_text/{stem}.jsonl`：逐页原始文本（每页一行 JSON）
- `data/chunks/chunks.jsonl`：2267 块（训练 1927 / 留出 340；正文 454 / 表格 1813）
- `data/chunks/stats.md` / `stats.json`：各报告块数、章节分布、8 张财务报表的页码与块数
- `docs/step2_抽检记录.md`：抽 10 块 + 全量自动校验的核对记录

**切块规则**

- 正文块：800 字/块、重合 120 字；同一节内可跨页（不跨节）；正文内嵌 `〔第X页〕` 标记，元数据 `page`–`page_end` 给出页码范围。
- 表格块：`find_tables()` 按行列还原成「一行一条记录」（` | ` 分隔），每块开头重复 表头；跨页续表沿用表名并标 `（…，续）`。
- 每块元数据：`chunk_id`（`报告#块号`）、`company`、`report_title`、`split`（train/holdout）、`section`、`page`/`page_end`、`kind`（text/table）、`n_chars`；表格块另有 `table_id`、`table_title`、`caliber`（合并/母公司）、`unit`、`continued`、`table_part`。
- 财务报表（合并/母公司资产负债表、利润表、现金流量表、所有者权益变动表）把 **表名 + 口径 + 单位** 写进块头，避免「合并/母公司口径混用」的坑（课件 p29 伊利现金流）。

## 造问答 + 冻结评测（Step 3）

```bash
python scripts/generate_qa.py all        # select → questions → answers → qc → filter → audit
python scripts/generate_qa.py questions  # 单步可重跑（LLM 结果有磁盘缓存 data/cache/llm/，不重复花钱）
python scripts/generate_qa.py audit      # 只重跑人工抽检删除（读 data/dataset/manual_drops.json）
python scripts/freeze_eval.py            # 冻结四格评测集（先冻结，再训练）
```

- 同一 DeepSeek（`deepseek-flash`）三个提示词分工：**提问**（投资者视角，每块 3 问，至少 1 个数字题）→ **作答**（董秘口径：结论 → 「」引原文 → 《报告名》第X页）→ **质检**（有据 0/1/2、自然 0/1、answerable、quote_ok、page_ok）。
- 只从 train split 的块造训练问答；2026 半年报（holdout）单独造「没训练过」的题。
- 结果：选块 164 → 提问 492 → 作答 492（答不了 86）→ 质检过滤留 395 → 人工抽检删 16 → **训练 350 条**（`data/dataset/train_qa.jsonl`）/ **留出 29 条**（`holdout_qa.jsonl`）。
- 人工抽检见 [`docs/step3_抽检记录.md`](docs/step3_抽检记录.md)（全量数值复核、答非所问扫描、随机抽 50 条逐条核对：0 条编造，删 1 条数值错误 + 15 条答非所问）。
- **冻结评测集** `data/dataset/eval_frozen.json`（seed 20261228，先冻结再训练）：

| 格 | cell | 条数 |
|---|---|---:|
| 训练过的事实 × 原问法 | `train_original` | 25 |
| 训练过的事实 × 换问法 | `train_paraphrase` | 25 |
| 没训练过的事实 × 原问法 | `holdout_original` | 27 |
| 没训练过的事实 × 换问法 | `holdout_paraphrase` | 27 |

## 目录结构

```
scripts/download_reports.py   从巨潮下载 6 份报告 + 写 manifest（无需登录/密钥）
scripts/extract_chunks.py     PyMuPDF 抽取 + 表格按行还原 + 切块（Step 2）
scripts/llm_client.py         DeepSeek 客户端（requests 直连 + 磁盘缓存）
scripts/generate_qa.py        Step 3 造问答：选块/提问/作答/质检/过滤/人工抽检
scripts/freeze_eval.py        冻结四格评测集
data/reports/manifest.csv     报告清单（PDF 本身在 .gitignore 里）
data/reports/*.pdf            下载的财报（不进仓库）
data/raw_text/                逐页抽取的文本（不进仓库）
data/chunks/                  切块结果（不进仓库）
data/dataset/                 训练/测试问答 JSONL
eval/                         评测脚本与对照表结果
notebooks/                    Colab 训练笔记本（Qwen3.5-2B QLoRA）
deliverables/                 一页结论 PDF、对照表截图
docs/                         路线图与抽检记录
```

## 环境

```bash
pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

- `.env` 放 DeepSeek key（从 `.env.example` 复制；**`.env` 已在 `.gitignore`**）。
- 训练在 Colab 上跑（免费 T4），见 `notebooks/`。

## 合规与安全

- 仓库、截图、notebook 输出里不出现任何 API key、密码、个人账号；`.env` 不入库。
- 财报原文来自公开披露，仅供课程学习；仓库只保留下载脚本与清单。
