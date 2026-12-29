# 贵州茅台「董秘」：财报问答 LoRA 微调

> 《学会使用大模型》第三周作业 · 方向 B（深度四·SFT 微调）

**一句话目标**：同一批财报，什么问题该建库、什么问题该微调——用「训练过/没训练过 × 原问法/换问法」四格对照，再加「A 的知识库 + 同一个小模型」把它量出来。

## 进度

- [x] **Step 0 立项**：目录、`git`、`.gitignore`（`.env` 与 PDF 不入库）
- [x] **Step 1 选公司、下财报**：贵州茅台 600519，6 份定期报告（5 份训练 + 1 份整份留出）
- [x] **Step 2 提取 + 切块**：2267 块（正文 454 / 表格 1813）；800 字/块、重合 120 字；表格按行还原，报表带「合并/母公司口径」；抽检见 [`docs/step2_抽检记录.md`](docs/step2_抽检记录.md)
- [x] **Step 3 造问答 + 质检 + 人工抽检**：164 块 → 492 问 → 质检留 395 → 人工抽检删 16 → **训练 350 / 留出 29**；四格评测集已冻结（25 / 25 / 27 / 27），见 [`docs/step3_抽检记录.md`](docs/step3_抽检记录.md)
- [x] **Step 4 LoRA 微调**：Colab T4，unsloth Qwen3.5-2B（4bit）+ LoRA（r=16、α=16、3 轮、lr=2e-4）→ 132 步、307 秒、loss 1.3272 → 0.6734；输出在 `eval/colab_outputs/`
- [x] **Step 5 四格对照 + 「知识库 + 同一个小模型」对照**：结论对 训练前 18.3% → 训练后 30.8% → 知识库 70.2%；引文对 0% / 0% / 14.4%；带引用 81.7% / 94.2% / 100%。见 [`docs/step5_结果与分析.md`](docs/step5_结果与分析.md)
- [x] **Step 6 一页结论 PDF + 对照表图 + 三行提交文本**：`deliverables/` 下 `一页结论.pdf`（A4 一页）、`四格对照表.png`、`fig_四格对照_结论对.png`、`提交三行.txt`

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

## LoRA 微调（Step 4）

- Colab 免费 T4 用的训练 notebook：[`notebooks/maotai_secretary_lora_colab.ipynb`](notebooks/maotai_secretary_lora_colab.ipynb)（说明见 [`notebooks/README.md`](notebooks/README.md)）
- 需要上传的两个文件都在 `data/dataset/`：`train_qa.jsonl`（350 条，训练）和 `eval_frozen.json`（104 条，训练前/后各跑一遍）；**绝不能拿 holdout_qa 训练**
- 课件的基线配置：unsloth → Qwen3.5-2B（4bit）→ LoRA（r=16、α=16、全部线性层）→ 3 轮、lr=2e-4、bs 2 × acum 4 → 存 adapter
- 跑完下载 5 个文件放回 `eval/colab_outputs/`：`eval_pre.jsonl`、`eval_post.jsonl`、`loss_history.json`、`loss_curve.png`、`maotai_lora_adapter.zip`（adapter zip 43 MB 只在本地，不入库）
- 实跑结果：132 步、307 秒、loss 1.3272 → 0.6734；LoRA 可训参数 10,911,744（0.49%）

## 判分与四格对照（Step 5）

```bash
python scripts/judge_eval.py pre post rag   # DeepSeek 当第三方评分员：结论对 / 引文对 / 带引用
python scripts/build_rag_prompts.py         # BM25 检索 top-5 片段 → eval/rag_prompts.jsonl（知识库对照用）
```

- **训练前** `eval_pre.jsonl`：Qwen3.5-2B 基座直接答 104 题（Colab 训练 notebook 第 5 节）
- **训练后** `eval_post.jsonl`：LoRA 微调后同一套 104 题
- **知识库** `eval_rag.jsonl`：BM25（jieba + 年份/报告期/数字轻加权）从 2267 块里取 top-5 原文片段，喂给**同一个未微调 Qwen3.5-2B** 作答（[`notebooks/maotai_rag_baseline_colab.ipynb`](notebooks/maotai_rag_baseline_colab.ipynb)；top-5 命中 gold 块 79/104）
- 判分：`eval/judge_{pre,post,rag}.jsonl`、`eval/step5_summary.json`、`eval/step5_table.md`；分析见 [`docs/step5_结果与分析.md`](docs/step5_结果与分析.md)

| 结论对 | 训练前 | 训练后 | 知识库 + 同一个小模型 |
|---|---:|---:|---:|
| 训练过 × 原问法 | 4.0% | 20.0% | 64.0% |
| 训练过 × 换问法 | 4.0% | 24.0% | 52.0% |
| 没训练过 × 原问法 | 37.0% | 40.7% | 81.5% |
| 没训练过 × 换问法 | 25.9% | 37.0% | 81.5% |
| **合计** | **18.3%** | **30.8%** | **70.2%** |

（引文对：0% / 0% / 14.4%；带引用：81.7% / 94.2% / 100%。「没训练过」的 54 题里 17 题是通用会计政策题、基座本来就会；真正 2026 新事实 37 题：0% → 13.5% → 75.7%。）

## 交付物（`deliverables/`）

| 文件 | 内容 |
|---|---|
| `一页结论.pdf` | A4 一页：一句话结论、做法、四格对照表、三条发现、结论 |
| `四格对照表.png` | 结论对 / 引文对 / 带引用 三张表（4 格 × 训练前/训练后/知识库） |
| `fig_四格对照_结论对.png` | 分组条形图（结论对率，4 格 × 三列） |
| `提交三行.txt` | 三行提交文本 |

重生成：`python scripts/make_deliverables.py`（matplotlib 图/表 → python-docx 排版 → Word COM 导出 PDF）

## 课程复核补充（2026-12-29）

按课程复核意见补上：**从财报生成问答的步骤（脚本 + 提示词）**、**可逐条复核的抽检记录**、**微调后 vs 同一小模型 + 检索 的实际回答**。

| 文件 | 内容 |
|---|---|
| `deliverables/补充_问答生成与抽检记录.pdf` | 4 页：① 生成步骤（10 步表 + 三个提示词原文）；② 逐条抽检规则 + 随机 50 条抽检样例表（4 剔除 + 11 通过）；③ 5 个实际回答对照（微调后 vs 同一 Qwen3.5-2B + 检索，原样回答节选） |
| `deliverables/抽检记录_492条.csv` / `抽检记录.xlsx` | 492 条生成问答逐条：原报告、页码、章节、类型、来源块 chunk_id、问题、回答、引文、引文页码、引文覆盖率、质检五项（有据/自然/可答/引文对/页码对）、质检说明、**最终结论（保留/剔除）与理由**、是否随机50抽检、是否进冻结评测；xlsx 另分 sheet |
| `deliverables/抽检样例_50条.csv` | 随机抽 50 条人工抽检样例（46 通过 / 4 剔除） |
| `notebooks/step3_qa_generation.ipynb` | 「从财报生成问答」可读版：三个提示词原文 + DeepSeek 调用代码 + 一条真实例子（S001-Q1 保留 / S137-Q2 剔除） |

- 生成脚本：`scripts/generate_qa.py`（`select / questions / answers / qc / filter / audit`）、`scripts/llm_client.py`、`scripts/freeze_eval.py`
- 复现：`python scripts/generate_qa.py all`；重生成补充材料：`python scripts/make_supplement.py`

## 目录结构

```
scripts/download_reports.py   从巨潮下载 6 份报告 + 写 manifest（无需登录/密钥）
scripts/extract_chunks.py     PyMuPDF 抽取 + 表格按行还原 + 切块（Step 2）
scripts/llm_client.py         DeepSeek 客户端（requests 直连 + 磁盘缓存）
scripts/generate_qa.py        Step 3 造问答：选块/提问/作答/质检/过滤/人工抽检
scripts/freeze_eval.py        冻结四格评测集
scripts/judge_eval.py         Step 5 判分：DeepSeek 评分员（结论对/引文对/带引用）
scripts/build_rag_prompts.py  Step 5 知识库对照：BM25 检索 top-5 片段 → rag_prompts.jsonl
scripts/make_deliverables.py  Step 6 交付物：对照图/表 PNG、一页结论 PDF、提交三行
scripts/make_supplement.py    复核补充：抽检记录 CSV/XLSX、抽检样例 50 条、补充 PDF
data/reports/manifest.csv     报告清单（PDF 本身在 .gitignore 里）
data/reports/*.pdf            下载的财报（不进仓库）
data/raw_text/                逐页抽取的文本（不进仓库）
data/chunks/                  切块结果（不进仓库）
data/dataset/                 训练/测试问答 JSONL
eval/                         评测脚本与对照表结果（colab_outputs/ 是 Colab 下载回来的原始输出）
notebooks/                    Colab 笔记本（LoRA 训练 + 知识库对照 RAG 基线）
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
